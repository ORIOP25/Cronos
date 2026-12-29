"""Immutable v1 snapshot and candidate values for independent verification.

Every accepted structure is copied into tuples and read-only mappings so the
caller cannot mutate a snapshot after construction. The classes here carry
philosophy-free data only; no clock, database, solver or environment access.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from itertools import pairwise
from types import MappingProxyType
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.scheduler.domain.calendar import Period, normalize_period
from app.scheduler.domain.debt import RecoveryAllocation
from app.scheduler.domain.demand import ModuleCredit
from app.scheduler.domain.planned_credit import HandSetHours
from app.scheduler.domain.priorities import PriorityWeights
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice, UnplacedModule
from app.scheduler.domain.published_changes import NEW_TEACHER_BUSY, TEACHER_CHANGED
from app.scheduler.domain.role_capacity import (
    DEFAULT_ROLE_MARGIN_PERCENT,
    DEFAULT_ROLE_WEEKS_PER_YEAR,
    ProtectedRoleSlot,
    TeacherMeeting,
    TeacherRole,
    iso_week_of,
    non_yielding_minutes,
    period_forbidden,
)
from app.scheduler.domain.role_capacity import (
    available_minutes as role_available_minutes,
)
from app.scheduler.domain.rule_primitives import Pin, SchoolRuleSet


class SchedulingStrategy(StrEnum):
    COMPLETE_GENERATION = "COMPLETE_GENERATION"
    ADAPTIVE_RECOVERY = "ADAPTIVE_RECOVERY"


def _frozen_flat(values: Mapping[int, int]) -> Mapping[int, int]:
    if any(type(key) is not int or type(value) is not int for key, value in values.items()):
        raise ValueError("Snapshot identifiers and minute values must be integers.")
    return MappingProxyType(dict(values))


def _frozen_nested(values: Mapping[int, Mapping[int, int]]) -> Mapping[int, Mapping[int, int]]:
    if any(type(key) is not int for key in values):
        raise ValueError("Snapshot assignment identifiers must be integers.")
    return MappingProxyType({key: _frozen_flat(row) for key, row in values.items()})


def _minute(value: time, name: str) -> None:
    if type(value) is not time or value.tzinfo is not None or value.second or value.microsecond:
        raise ValueError(f"{name} must be a naive minute-precision local time.")


def _minute_of_day(value: time) -> int:
    return value.hour * 60 + value.minute


@dataclass(frozen=True)
class LunchRule:
    """Mandatory continuous lunch break inside a local window.

    The rule is a fixed school policy, so it is an immutable snapshot value.
    School hours sit between 08:00 and 20:00 and are unaffected by local clock
    changes, so the break is measured in local minutes of the same school date.
    """

    window_start: time
    window_end: time
    minimum_minutes: int

    def __post_init__(self) -> None:
        _minute(self.window_start, "window_start")
        _minute(self.window_end, "window_end")
        if self.window_start >= self.window_end:
            raise ValueError("A lunch window must have a positive duration.")
        if type(self.minimum_minutes) is not int or self.minimum_minutes <= 0:
            raise ValueError("A lunch minimum must be a positive integer.")
        if self.minimum_minutes > _minute_of_day(self.window_end) - _minute_of_day(
            self.window_start
        ):
            raise ValueError("A lunch minimum cannot exceed its window duration.")

    @property
    def window_start_minutes(self) -> int:
        return _minute_of_day(self.window_start)

    @property
    def window_end_minutes(self) -> int:
        return _minute_of_day(self.window_end)


def continuous_break_minutes(occupied: Sequence[tuple[int, int]], rule: LunchRule) -> int:
    """Longest continuous free interval inside the window, in local minutes.

    Short separated gaps never sum: only a single uninterrupted interval can
    satisfy the rule. A resource free during the whole window returns the full
    window length.
    """
    start = rule.window_start_minutes
    end = rule.window_end_minutes
    cursor = start
    longest = 0
    for occupied_start, occupied_end in sorted(occupied):
        if occupied_end <= start:
            continue
        if occupied_start >= end:
            break
        if occupied_start > cursor:
            longest = max(longest, occupied_start - cursor)
        cursor = max(cursor, min(occupied_end, end))
    return max(longest, end - cursor)


@dataclass(frozen=True)
class HomeRoom:
    """A class's home room, listed only while the room is valid for the class (D13)."""

    class_id: int
    room_id: int


@dataclass(frozen=True)
class SwapGap:
    """The gap minutes of one class day before a day swap, and how many the swap opened.

    ``given`` are the lessons of the class that day that the plan no longer holds.
    """

    class_id: int
    day: date
    before: int
    opened: int
    given: tuple[Period, ...] = ()


@dataclass(frozen=True)
class TeacherPresenceRule:
    """Optional school-defined presence rule for one teacher (D01, D03, D05, D06).

    The minimum and the maximum gap travel together: a rule either has both, in
    whole minutes, or neither. It is an immutable snapshot value; the pure split
    and compliance rules live in ``teacher_presence.py``.
    """

    teacher_id: int
    lunch_required: bool = True
    minimum_minutes: int | None = None
    max_gap_minutes: int | None = None

    def __post_init__(self) -> None:
        if type(self.teacher_id) is not int or self.teacher_id <= 0:
            raise ValueError("A presence rule needs a positive teacher ID.")
        if type(self.lunch_required) is not bool:
            raise ValueError("The lunch requirement must be a boolean.")
        has_minimum = self.minimum_minutes is not None
        has_gap = self.max_gap_minutes is not None
        if has_minimum != has_gap:
            raise ValueError("A presence minimum and gap must both be set or both absent.")
        if has_minimum:
            if type(self.minimum_minutes) is not int or self.minimum_minutes <= 0:
                raise ValueError("The presence minimum must be positive whole minutes.")
            if type(self.max_gap_minutes) is not int or self.max_gap_minutes < 0:
                raise ValueError("The presence gap must be nonnegative whole minutes.")

    @property
    def is_default(self) -> bool:
        """The rule a new teacher starts with: lunch required and no minimum."""
        return self.lunch_required and self.minimum_minutes is None


LESSON_IDENTITY_STRIDE = 1_000_000
DEFAULT_TRAVEL_MINUTES = 30


def allocate_lesson_identity(assignment_id: int, rank: int, used: set[int]) -> int:
    """Next free lesson identity, never reusing a published or allocated ID."""
    identity = assignment_id * LESSON_IDENTITY_STRIDE + rank
    while identity in used:
        identity += 1
    used.add(identity)
    return identity


def _validate_executed_minutes(
    assignments: Mapping[int, Assignment],
    executed: Mapping[int, Mapping[int, int]],
) -> None:
    if not isinstance(executed, Mapping):
        raise ValueError("Executed progress must be a mapping.")
    for assignment_id, modules in executed.items():
        if type(assignment_id) is not int or assignment_id not in assignments:
            raise ValueError("Executed progress references an unknown assignment.")
        if not isinstance(modules, Mapping):
            raise ValueError("Executed progress must map modules to minutes.")
        assignment = assignments[assignment_id]
        required = {module.module_id: module.required_minutes for module in assignment.modules}
        for module_id, minutes in modules.items():
            if module_id not in required:
                raise ValueError("Executed progress references an unknown module.")
            if type(minutes) is not int or not 0 <= minutes <= required[module_id]:
                raise ValueError("Executed minutes are outside the module requirement.")


def _advance_frontier(
    modules: list[ModuleRequirement], cursor: Mapping[int, int], frontier: int
) -> int:
    while (
        frontier < len(modules)
        and cursor[modules[frontier].module_id] == modules[frontier].required_minutes
    ):
        frontier += 1
    return frontier


def _validate_protected_chronology(
    protected: tuple[ScheduledLesson, ...],
    assignments: Mapping[int, Assignment],
    executed: Mapping[int, Mapping[int, int]],
) -> None:
    for assignment in assignments.values():
        lessons = sorted(
            (lesson for lesson in protected if lesson.assignment_id == assignment.assignment_id),
            key=lambda lesson: (
                lesson.period.school_date,
                lesson.period.start_utc,
                lesson.lesson_id,
            ),
        )
        if not lessons:
            continue
        modules = sorted(assignment.modules, key=lambda module: module.sequence)
        sequence = {module.module_id: module.sequence for module in modules}
        cursor = {
            module.module_id: executed.get(assignment.assignment_id, {}).get(module.module_id, 0)
            for module in modules
        }
        frontier = _advance_frontier(modules, cursor, 0)
        for lesson in lessons:
            for slice_ in sorted(
                lesson.slices,
                key=lambda row: (sequence.get(row.module_id, 0), row.offset_minutes),
            ):
                if frontier >= len(modules):
                    raise ValueError("Protected slices exceed the assignment modules.")
                module = modules[frontier]
                if (
                    slice_.module_id != module.module_id
                    or slice_.offset_minutes != cursor[module.module_id]
                ):
                    raise ValueError("Protected slices do not form a chronological prefix.")
                cursor[module.module_id] += slice_.credit_minutes
                if cursor[module.module_id] > module.required_minutes:
                    raise ValueError("Protected slices exceed the module requirement.")
                frontier = _advance_frontier(modules, cursor, frontier)


def split_consumed_lessons(
    lessons: Sequence[ScheduledLesson],
    assignments: Mapping[int, Assignment],
    executed: Mapping[int, Mapping[int, int]],
    hand_set: HandSetHours,
) -> tuple[tuple[ScheduledLesson, ...], tuple[ScheduledLesson, ...]]:
    """Split past unlogged lessons into ``(consumed, active)``.

    Only the hours that a person wrote by hand after a lesson hold it. The other minutes
    belong to another lesson: to one with a log, or to a substitution that is planned.
    A joint lesson with a number for some of its classes only is held once the joint
    progress reaches it: until then the other classes still need the hour.

    ponytail: a lesson of two modules is in the total when either of them was written.
    """
    consumed: list[ScheduledLesson] = []
    active: list[ScheduledLesson] = []
    for lesson in lessons:
        assignment = assignments.get(lesson.assignment_id)
        completed = executed.get(lesson.assignment_id, {})
        held = (
            ()
            if assignment is None
            else [
                hand_set.lesson_left_to_add(
                    class_id,
                    assignment.modules,
                    completed,
                    [ModuleCredit(row.module_id, row.credit_minutes) for row in lesson.slices],
                    {},
                    lesson.period.end_utc,
                    str(lesson.lesson_id),
                )
                == ()
                for class_id in assignment.class_ids
            ]
        )
        reached = all(
            row.offset_minutes + row.credit_minutes <= completed.get(row.module_id, 0)
            for row in lesson.slices
        )
        is_consumed = any(held) and (all(held) or reached)
        (consumed if is_consumed else active).append(lesson)
    return tuple(consumed), tuple(active)


def split_uncredited_lessons(
    lessons: Sequence[ScheduledLesson],
    assignments: Mapping[int, Assignment],
    executed: Mapping[int, Mapping[int, int]],
) -> tuple[tuple[ScheduledLesson, ...], tuple[ScheduledLesson, ...]]:
    """Split past unlogged lessons into ``(credited, uncredited)``.

    A past lesson earns credit while the curriculum of its assignment still has
    room for it, oldest first. A lesson beyond that room (the assignment closed
    or shrank) is history without credit: it is kept, it never counts. So is a
    lesson with a slice of a module the assignment no longer holds: it keeps its
    slices, because a started lesson is never re-projected onto another module.
    """
    by_assignment: dict[int, list[ScheduledLesson]] = {}
    for lesson in lessons:
        by_assignment.setdefault(lesson.assignment_id, []).append(lesson)
    credited: list[ScheduledLesson] = []
    uncredited: list[ScheduledLesson] = []
    for assignment_id, rows in by_assignment.items():
        assignment = assignments.get(assignment_id)
        if assignment is None:
            credited.extend(rows)
            continue
        room = sum(module.required_minutes for module in assignment.modules) - sum(
            executed.get(assignment_id, {}).values()
        )
        held = {module.module_id for module in assignment.modules}
        for lesson in sorted(
            rows, key=lambda row: (row.period.school_date, row.period.start_utc, row.lesson_id)
        ):
            if lesson.credit_minutes > room or any(
                piece.module_id not in held for piece in lesson.slices
            ):
                uncredited.append(lesson)
                continue
            room -= lesson.credit_minutes
            credited.append(lesson)
    return tuple(credited), tuple(uncredited)


def hand_over_future_lessons(
    lessons: Sequence[ScheduledLesson],
    unit_teachers: Mapping[int, int],
    *,
    now_utc: datetime,
    causes: dict[int, str] | None = None,
) -> tuple[ScheduledLesson, ...]:
    """Future lessons recorded with a former teacher pass to the current teacher of their unit.

    A lesson that starts after ``now_utc`` keeps its slot and loses the recorded
    teacher, so the unit's current teacher gives it (F1-W06). That teacher may
    already have another lesson at the same time: the lesson is then released.
    Of two handed-over lessons that collide, the earlier one stays.

    With ``causes``, records the W07 reason of each handed-over lesson: ``TEACHER_CHANGED``
    when it stays with another teacher, ``NEW_TEACHER_BUSY`` when the new teacher is busy.
    """
    handed = {
        lesson.lesson_id: lesson
        for lesson in lessons
        if lesson.teacher_id is not None and lesson.period.start_utc > now_utc
    }
    busy: dict[int, list[Period]] = {}
    for lesson in lessons:
        teacher_id = lesson.teacher_id or unit_teachers.get(lesson.assignment_id)
        if lesson.lesson_id not in handed and teacher_id is not None:
            busy.setdefault(teacher_id, []).append(lesson.period)
    released: set[int] = set()
    for lesson in sorted(handed.values(), key=lambda row: (row.period.start_utc, row.lesson_id)):
        new_teacher = unit_teachers[lesson.assignment_id]
        periods = busy.setdefault(new_teacher, [])
        if any(
            lesson.period.start_utc < other.end_utc and other.start_utc < lesson.period.end_utc
            for other in periods
        ):
            released.add(lesson.lesson_id)
            if causes is not None:
                causes[lesson.lesson_id] = NEW_TEACHER_BUSY
        else:
            periods.append(lesson.period)
            if causes is not None and new_teacher != lesson.teacher_id:
                causes[lesson.lesson_id] = TEACHER_CHANGED
    return tuple(
        replace(lesson, teacher_id=None) if lesson.lesson_id in handed else lesson
        for lesson in lessons
        if lesson.lesson_id not in released
    )


def _validate_protected_lessons(
    protected: tuple[ScheduledLesson, ...],
    assignments: Mapping[int, Assignment],
    executed: Mapping[int, Mapping[int, int]],
) -> None:
    for lesson in protected:
        assignment = assignments.get(lesson.assignment_id)
        if assignment is None:
            raise ValueError("A protected lesson references an unknown assignment.")
        modules = {module.module_id: module for module in assignment.modules}
        for slice_ in lesson.slices:
            module = modules.get(slice_.module_id)
            if slice_.lesson_id != lesson.lesson_id:
                raise ValueError("A protected slice references another lesson.")
            if module is None:
                raise ValueError("A protected slice references an unknown module.")
            if slice_.offset_minutes + slice_.credit_minutes > module.required_minutes:
                raise ValueError("A protected slice exceeds its module requirement.")
        if sum(slice_.credit_minutes for slice_ in lesson.slices) != lesson.credit_minutes:
            raise ValueError("Protected slices do not sum to the lesson credit.")
    _validate_protected_chronology(protected, assignments, executed)


def _validate_baseline_lessons(
    baseline: tuple[ScheduledLesson, ...],
    assignments: Mapping[int, Assignment],
) -> None:
    """The published baseline may be stale, so only structural facts are checked.

    Room eligibility, calendar and resource conflicts are assessed separately:
    a published baseline invalidated by new data is exactly what AdaptiveRecovery
    must detect instead of keeping.
    """
    seen: set[int] = set()
    for lesson in baseline:
        if lesson.lesson_id in seen:
            raise ValueError("Baseline lesson identities must be unique.")
        seen.add(lesson.lesson_id)
        assignment = assignments.get(lesson.assignment_id)
        if assignment is None:
            raise ValueError("A baseline lesson references an unknown assignment.")
        modules = {module.module_id: module for module in assignment.modules}
        for slice_ in lesson.slices:
            module = modules.get(slice_.module_id)
            if (
                module is None
                or slice_.lesson_id != lesson.lesson_id
                or slice_.offset_minutes + slice_.credit_minutes > module.required_minutes
            ):
                raise ValueError("A baseline slice leaves its assignment module.")
        if sum(slice_.credit_minutes for slice_ in lesson.slices) != lesson.credit_minutes:
            raise ValueError("Baseline slices do not sum to the lesson credit.")


def _validate_accountability(
    assignments: Mapping[int, Assignment],
    claim_assignments: Mapping[int, int],
    open_debt_minutes: Mapping[int, int],
    reservations: tuple[RecoveryAllocation, ...],
) -> None:
    for assignment_id in claim_assignments.values():
        if assignment_id not in assignments:
            raise ValueError("A debt claim references an unknown assignment.")
    for allocation in reservations:
        if allocation.claim_id not in open_debt_minutes:
            raise ValueError("A recovery reservation references an unknown debt claim.")


def _validate_precedences(
    assignments: Mapping[int, Assignment],
    precedences: tuple[tuple[int, int], ...],
) -> None:
    """Precedence edges must reference known units and form a DAG (WBS 2.3.2)."""
    if type(precedences) is not tuple:
        raise ValueError("Precedences must be a tuple of unit pairs.")
    edges: dict[int, list[int]] = {}
    for edge in precedences:
        if type(edge) is not tuple or len(edge) != 2:
            raise ValueError("Each precedence must be a pair of unit identifiers.")
        source, target = edge
        if source not in assignments or target not in assignments:
            raise ValueError("A precedence references an unknown unit.")
        if source == target:
            raise ValueError("A unit cannot precede itself.")
        edges.setdefault(source, []).append(target)
    visiting: set[int] = set()
    visited: set[int] = set()

    def _walk(node: int) -> None:
        visiting.add(node)
        for following in edges.get(node, ()):
            if following in visiting:
                raise ValueError("Unit precedences must not contain cycles.")
            if following not in visited:
                _walk(following)
        visiting.discard(node)
        visited.add(node)

    for node in assignments:
        if node not in visited:
            _walk(node)


def _validate_claim_classes(
    assignments: Mapping[int, Assignment],
    claim_assignments: Mapping[int, int],
    claim_classes: Mapping[int, int],
) -> None:
    """Each debt claim may name the class it belongs to (WBS 2.3.2)."""
    for claim_id, class_id in claim_classes.items():
        if claim_id not in claim_assignments:
            raise ValueError("A debt claim class references an unknown claim.")
        assignment = assignments[claim_assignments[claim_id]]
        if class_id not in assignment.class_ids:
            raise ValueError("A debt claim class does not belong to its unit.")


def _unavailability_days(
    rows: tuple[Unavailability, ...],
) -> Mapping[tuple[str, int, date], tuple[Unavailability, ...]]:
    """Per-day index so annual checks stay linear in the relevant rows.

    A period never crosses its school date, so indexing by date is exact and
    keeps eligibility checks cheap at school scale.
    """
    days: dict[tuple[str, int, date], list[Unavailability]] = {}
    for row in rows:
        key = (row.resource_type.value, row.resource_id, row.period.school_date)
        days.setdefault(key, []).append(row)
    return MappingProxyType({key: tuple(values) for key, values in days.items()})


@dataclass(frozen=True)
class GridSlot:
    """One recurring school period in local school time."""

    day_of_week: int
    start_local: time
    end_local: time
    building_id: int | None = None

    def __post_init__(self) -> None:
        if type(self.day_of_week) is not int or not 0 <= self.day_of_week <= 6:
            raise ValueError("Grid weekdays must be numbers from 0 to 6.")
        _minute(self.start_local, "start_local")
        _minute(self.end_local, "end_local")
        if self.start_local >= self.end_local:
            raise ValueError("A grid slot must have a positive local duration.")
        if self.building_id is not None and (
            type(self.building_id) is not int or self.building_id <= 0
        ):
            raise ValueError("Grid slot building ID must be a positive integer when present.")

    @property
    def duration_minutes(self) -> int:
        return _minute_of_day(self.end_local) - _minute_of_day(self.start_local)

    @property
    def local_minutes(self) -> tuple[int, int]:
        return _minute_of_day(self.start_local), _minute_of_day(self.end_local)

    def matches(self, period: Period) -> bool:
        return (
            self.day_of_week == period.school_date.weekday()
            and self.start_local == period.start_local
            and self.end_local == period.end_local
            and (
                self.building_id is None
                or period.building_id is None
                or self.building_id == period.building_id
            )
        )


class LessonInterval(tuple):
    """(start, end) local minutes of a booked lesson that remembers its building.

    It equals and hashes as the plain pair, so slot matching ignores the building.
    Rebuilding it as ``(start, end)`` loses the building.
    """

    building_id: int | None

    def __new__(cls, start: int, end: int, building_id: int | None = None) -> LessonInterval:
        interval = super().__new__(cls, (start, end))
        interval.building_id = building_id
        return interval

    def __getnewargs__(self) -> tuple[int, int, int | None]:
        return (*self, self.building_id)

    @classmethod
    def of(cls, period: Period) -> LessonInterval:
        return cls(
            _minute_of_day(period.start_local),
            _minute_of_day(period.end_local),
            period.building_id,
        )


def _building_order(building_id: int | None) -> int:
    return building_id or 0


class DayGrid(tuple):
    """The slots of one weekday in time order.

    ``hours`` holds each building's local-minute intervals, and is ``None`` when
    there is only one building, the case that needs no work.
    """

    hours: Mapping[int | None, set[tuple[int, int]]] | None

    def __new__(cls, slots: Iterable[GridSlot] = ()) -> DayGrid:
        grid = super().__new__(
            cls,
            sorted(
                slots,
                key=lambda slot: (
                    slot.start_local,
                    slot.end_local,
                    _building_order(slot.building_id),
                ),
            ),
        )
        hours: dict[int | None, set[tuple[int, int]]] = {}
        for slot in grid:
            hours.setdefault(slot.building_id, set()).add(slot.local_minutes)
        grid.hours = hours if len(hours) > 1 else None
        return grid

    def __getnewargs__(self) -> tuple[tuple[GridSlot, ...]]:
        return (tuple(self),)


def _day_buildings(
    hours: Mapping[int | None, set[tuple[int, int]]], lessons: Sequence[tuple[int, int]]
) -> set[int | None]:
    """The buildings of the lessons; minutes decide only for a lesson without one."""
    order = sorted(hours, key=_building_order)
    used = {
        row.building_id
        for row in lessons
        if isinstance(row, LessonInterval) and row.building_id in hours
    }
    loose = {
        tuple(row)
        for row in lessons
        if getattr(row, "building_id", None) not in hours
        and not any(tuple(row) in hours[building] for building in used)
    }
    if loose:
        whole = [building for building in order if loose <= hours[building]][:1]
        used.update(
            whole
            or [
                building
                for interval in loose
                for building in [row for row in order if interval in hours[row]][:1]
            ]
        )
    return used or {order[0]}


def day_timeline(
    slots: Sequence[GridSlot], occupied: Iterable[tuple[int, int]]
) -> Sequence[GridSlot]:
    """The hours one resource day follows, out of the weekday slots of every building.

    A day in one building follows that building's slots. A travel day, with
    lessons in two buildings, follows its lessons plus every hour of either
    building that no lesson overlaps, shared time counted once. So a break that
    only the other building teaches through is no gap.
    """
    grid = slots if type(slots) is DayGrid else DayGrid(slots)
    if grid.hours is None:
        return grid
    lessons = tuple(occupied)
    used = _day_buildings(grid.hours, lessons)
    taught = [slot for slot in grid if slot.building_id in used]
    if len(used) == 1:
        return taught
    busy = {tuple(row) for row in lessons}
    holes = [
        (start, end)
        for start, end in (slot.local_minutes for slot in taught)
        if not any(left < end and start < right for left, right in busy)
    ]
    marks = sorted({minute for interval in holes for minute in interval})
    free = {
        (start, end)
        for start, end in pairwise(marks)
        if any(left <= start and end <= right for left, right in holes)
    }
    return [
        GridSlot(grid[0].day_of_week, time(*divmod(start, 60)), time(*divmod(end, 60)))
        for start, end in sorted(busy | free)
    ]


class UnavailableResource(StrEnum):
    CLASS = "class"
    TEACHER = "teacher"
    ROOM = "room"


@dataclass(frozen=True)
class Unavailability:
    """One interval where a resource cannot be used.

    A period with a building is a mark of that building's timeslot and counts only
    there. A physical fact (lesson, reservation, constraint, lunch, role, meeting)
    carries no building and counts everywhere, whatever the hour grid.

    ``origin`` names where the row came from for the W07 cause (``meeting``, ``role``,
    ``substitution``, ``teacher``, ``class``, ``room``), or None when not needed. It
    never changes equality, hashing or the digest of existing snapshots.
    """

    resource_type: UnavailableResource
    resource_id: int
    period: Period
    origin: str | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        if type(self.resource_type) is not UnavailableResource:
            raise ValueError("Unavailability needs a known resource type.")
        if type(self.resource_id) is not int or self.resource_id <= 0:
            raise ValueError("Unavailability needs a positive resource ID.")
        if type(self.period) is not Period:
            raise ValueError("Unavailability needs a normalized Period.")
        if self.origin is not None and type(self.origin) is not str:
            raise ValueError("Unavailability origin must be text when present.")

    @classmethod
    def physical(
        cls,
        resource_type: UnavailableResource,
        resource_id: int,
        period: Period,
        *,
        origin: str | None = None,
    ) -> Unavailability:
        """A physical fact: the resource is busy in every building at this time."""
        return cls(resource_type, resource_id, replace(period, building_id=None), origin=origin)

    def overlaps(self, other: Period) -> bool:
        buildings = (self.period.building_id, other.building_id)
        if None not in buildings and buildings[0] != buildings[1]:
            return False
        return self.period.start_utc < other.end_utc and other.start_utc < self.period.end_utc


@dataclass(frozen=True)
class Assignment:
    """One planning unit: a class or a joint group of classes (WBS 2.3.1).

    ``class_ids`` is the sorted, non-empty tuple of member classes. A unit with
    one class plans exactly as before; a joint unit occupies every member class.
    """

    assignment_id: int
    class_ids: tuple[int, ...]
    subject_id: int
    teacher_id: int
    eligible_room_ids: frozenset[int]
    modules: tuple[ModuleRequirement, ...]
    needs_special_room: bool = False

    def __post_init__(self) -> None:
        if type(self.needs_special_room) is not bool:
            raise ValueError("The special-room flag must be a boolean.")
        for name in ("assignment_id", "subject_id", "teacher_id"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer.")
        class_ids = tuple(self.class_ids)
        if not class_ids:
            raise ValueError("An assignment needs at least one class.")
        if any(type(class_id) is not int or class_id <= 0 for class_id in class_ids):
            raise ValueError("Class IDs must be positive integers.")
        if tuple(sorted(class_ids)) != class_ids or len(set(class_ids)) != len(class_ids):
            raise ValueError("Class IDs must be sorted and distinct.")
        object.__setattr__(self, "class_ids", class_ids)
        if not self.eligible_room_ids or any(
            type(room_id) is not int or room_id <= 0 for room_id in self.eligible_room_ids
        ):
            raise ValueError("An assignment needs positive eligible room IDs.")
        if not self.modules:
            raise ValueError("An assignment needs at least one module.")
        module_ids = [module.module_id for module in self.modules]
        if len(set(module_ids)) != len(module_ids):
            raise ValueError("Module IDs must be unique within an assignment.")
        sequences = [module.sequence for module in self.modules]
        if len(set(sequences)) != len(sequences):
            raise ValueError("Module sequences must be unique within an assignment.")
        object.__setattr__(self, "eligible_room_ids", frozenset(self.eligible_room_ids))
        object.__setattr__(self, "modules", tuple(self.modules))


@dataclass(frozen=True)
class ScheduledLesson:
    lesson_id: int
    assignment_id: int
    period: Period
    room_id: int
    credit_minutes: int
    slices: tuple[ModuleSlice, ...]
    source_lesson_id: int | None = None
    teacher_id: int | None = None
    class_ids: tuple[int, ...] | None = None

    def __post_init__(self) -> None:
        if type(self.lesson_id) is not int or self.lesson_id <= 0:
            raise ValueError("lesson_id must be a positive integer.")
        if type(self.assignment_id) is not int or self.assignment_id <= 0:
            raise ValueError("assignment_id must be a positive integer.")
        if type(self.period) is not Period:
            raise ValueError("period must be a normalized Period.")
        expected = normalize_period(
            self.period.school_date,
            self.period.start_local,
            self.period.end_local,
            self.period.timezone_name,
        )
        if expected.start_utc != self.period.start_utc or expected.end_utc != self.period.end_utc:
            raise ValueError("The period UTC instants do not match its local school times.")
        if type(self.room_id) is not int or self.room_id <= 0:
            raise ValueError("room_id must be a positive integer.")
        if type(self.credit_minutes) is not int or self.credit_minutes <= 0:
            raise ValueError("credit_minutes must be a positive integer.")
        if self.credit_minutes > self.period.duration_minutes:
            raise ValueError("Curricular credit cannot exceed physical duration.")
        if type(self.slices) is not tuple:
            raise ValueError("Slices must be a tuple.")
        for name in ("source_lesson_id", "teacher_id"):
            value = getattr(self, name)
            if value is not None and (type(value) is not int or value <= 0):
                raise ValueError(f"{name} must be a positive integer when present.")
        if self.class_ids is not None:
            class_ids = tuple(self.class_ids)
            if not class_ids or any(
                type(class_id) is not int or class_id <= 0 for class_id in class_ids
            ):
                raise ValueError("class_ids must hold positive integers when present.")
            if tuple(sorted(class_ids)) != class_ids or len(set(class_ids)) != len(class_ids):
                raise ValueError("class_ids must be sorted and distinct.")
            object.__setattr__(self, "class_ids", class_ids)


@dataclass(frozen=True)
class ClassBuildingDayRule:
    """A class attends another building on one weekday inside a date range (F3-D08)."""

    class_id: int
    weekday: int
    building_id: int
    valid_from: date | None = None
    valid_until: date | None = None

    def __post_init__(self) -> None:
        for name in ("class_id", "building_id"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer.")
        if type(self.weekday) is not int or not 0 <= self.weekday <= 6:
            raise ValueError("Building day weekdays must be numbers from 0 to 6.")
        for name in ("valid_from", "valid_until"):
            value = getattr(self, name)
            if value is not None and type(value) is not date:
                raise ValueError(f"{name} must be a date when present.")
        if (
            self.valid_from is not None
            and self.valid_until is not None
            and self.valid_until < self.valid_from
        ):
            raise ValueError("A building day range must end on or after its start.")


def _validate_building_map(values: Mapping[int, int], name: str) -> None:
    if any(
        type(key) is not int or key <= 0 or type(value) is not int or value <= 0
        for key, value in values.items()
    ):
        raise ValueError(f"{name} must map positive integer identifiers.")


def building_of_class_on(
    day_rules: Iterable[ClassBuildingDayRule],
    default_buildings: Mapping[int, int],
    class_id: int,
    day: date,
) -> int | None:
    """Building of a class on a date: the active day rule, else its default (F3-D08)."""
    for rule in day_rules:
        if (
            rule.class_id == class_id
            and rule.weekday == day.weekday()
            and (rule.valid_from is None or rule.valid_from <= day)
            and (rule.valid_until is None or day <= rule.valid_until)
        ):
            return rule.building_id
    return default_buildings.get(class_id)


def shared_rooms(
    room_building: Mapping[int, int],
    grid_buildings: Set[int],
    class_buildings: Iterable[int | None],
    day_buildings: Iterable[int],
) -> frozenset[int]:
    """Rooms of a place outside the school, which several classes may use at once (S20).

    A place is a building without its own grid to which no class belongs, in a
    school where every class has a building. ``class_buildings`` holds one entry
    per class of the school.
    """
    homes = set(class_buildings)
    if None in homes:
        return frozenset()
    used = homes | set(day_buildings) | set(grid_buildings)
    return frozenset(room for room, building in room_building.items() if building not in used)


def rooms_in_shared_use(
    shared: frozenset[int],
    pins: Iterable[Pin],
    lessons: Iterable[ScheduledLesson],
    usual_rooms: Mapping[int, Set[int]],
) -> frozenset[int]:
    """Of the ``shared_rooms``, those a snapshot treats as shared (S20).

    A room is shared when a pin asks for it as a place, or when a loaded lesson
    shows an activity there: it is not a usual room of any assignment, or another
    lesson is in it at the same time. A venue with ordinary lessons only, a gym or
    a pool, keeps its rooms exclusive.
    """
    used = {room for pin in pins for room in pin.room_ids}
    ordinary = {room for rooms in usual_rooms.values() for room in rooms}
    taken: defaultdict[int, list[Period]] = defaultdict(list)
    for lesson in lessons:
        others = taken[lesson.room_id]
        if lesson.room_id not in ordinary or any(
            lesson.period.overlaps(period) for period in others
        ):
            used.add(lesson.room_id)
        others.append(lesson.period)
    return shared & used


def is_physically_protected(snapshot: PlanningSnapshot, period: Period) -> bool:
    """Past instants and protected dates cannot receive new lessons."""
    if period.school_date in snapshot.protected_dates:
        return True
    return snapshot.now_utc is not None and period.start_utc <= snapshot.now_utc


@dataclass(frozen=True)
class PlanningSnapshot:
    strategy: SchedulingStrategy
    origin: date
    preferred_end_date: date
    hard_end_date: date
    timezone_name: str
    grid_slots: tuple[GridSlot, ...]
    assignments: tuple[Assignment, ...]
    executed_minutes: Mapping[int, Mapping[int, int]]
    blocked_dates: frozenset[date]
    unavailable: tuple[Unavailability, ...]
    soft_unavailable: tuple[Unavailability, ...] = ()
    class_blocked_dates: Mapping[int, frozenset[date]] = field(default_factory=dict)
    protected_lessons: tuple[ScheduledLesson, ...] = ()
    baseline_lessons: tuple[ScheduledLesson, ...] = ()
    protected_dates: frozenset[date] = frozenset()
    now_utc: datetime | None = None
    reservations: tuple[RecoveryAllocation, ...] = ()
    open_debt_minutes: Mapping[int, int] = field(default_factory=dict)
    claim_assignments: Mapping[int, int] = field(default_factory=dict)
    precedences: tuple[tuple[int, int], ...] = ()
    claim_classes: Mapping[int, int] = field(default_factory=dict)
    active_version_id: int | None = None
    lunch_rule: LunchRule | None = None
    teacher_presence: tuple[TeacherPresenceRule, ...] = ()
    home_rooms: tuple[HomeRoom, ...] = ()
    reserved_lesson_ids: frozenset[int] = frozenset()
    priority_weights: PriorityWeights | None = None
    authorized_after_preferred_class_ids: frozenset[int] | None = None
    teacher_lunch_days: frozenset[tuple[int, date]] = frozenset()
    # Cargos periods: soft like Adicionais, yet outside the availability capacity (W06).
    role_unavailable: tuple[Unavailability, ...] = ()
    # The teacher's own lunch intervals (W08); also present in ``unavailable``.
    teacher_lunch_blocks: tuple[Unavailability, ...] = ()
    # Teachers whose assignments stay in the snapshot for history but are not scheduled (W01).
    inactive_teacher_ids: frozenset[int] = frozenset()
    # Buildings (W16): empty defaults keep single-building snapshots identical (F3-I08).
    class_building_ids: Mapping[int, int] = field(default_factory=dict)
    class_building_days: tuple[ClassBuildingDayRule, ...] = ()
    room_building: Mapping[int, int] = field(default_factory=dict)
    building_grid: Mapping[int, int] = field(default_factory=dict)
    # Rooms that are never exclusive: see ``shared_rooms``.
    shared_room_ids: frozenset[int] = frozenset()
    travel_minutes: int = DEFAULT_TRAVEL_MINUTES
    # Roles and meetings (W22): empty defaults keep legacy snapshots identical (F3-I08).
    role_weeks_per_year: int = DEFAULT_ROLE_WEEKS_PER_YEAR
    role_margin_percent: int = DEFAULT_ROLE_MARGIN_PERCENT
    teacher_roles: tuple[TeacherRole, ...] = ()
    protected_role_slots: tuple[ProtectedRoleSlot, ...] = ()
    teacher_meetings: tuple[TeacherMeeting, ...] = ()
    # Dated school rules the unavailability rows cannot carry (W04); None without any.
    school_rules: SchoolRuleSet | None = None
    # Published lessons that a day swap moved, as they were (W27). Only the diff and
    # the comparison with the published timetable read them; never part of the digest.
    relocated_from: Mapping[int, ScheduledLesson] = field(default_factory=dict)
    # Class days where a day swap opened a gap (W18). For the report only: not in the digest.
    swap_gaps: tuple[SwapGap, ...] = ()

    def __post_init__(self) -> None:
        if type(self.strategy) is not SchedulingStrategy:
            raise ValueError("A snapshot needs an explicit scheduling strategy.")
        if type(self.origin) is not date or type(self.preferred_end_date) is not date:
            raise ValueError("Scheduling dates must be dates.")
        if type(self.hard_end_date) is not date:
            raise ValueError("The hard end date must be a date.")
        if not self.origin <= self.preferred_end_date <= self.hard_end_date:
            raise ValueError("Scheduling dates must satisfy origin <= preferred <= hard end.")
        try:
            ZoneInfo(self.timezone_name)
        except (ZoneInfoNotFoundError, TypeError, ValueError) as exc:
            raise ValueError("Unknown school timezone.") from exc
        if not self.grid_slots or type(self.grid_slots) is not tuple:
            raise ValueError("A snapshot needs at least one concrete grid slot.")
        if any(type(slot) is not GridSlot for slot in self.grid_slots):
            raise ValueError("Grid slots must be GridSlot values.")
        if not self.assignments:
            raise ValueError("A snapshot needs at least one assignment.")
        if len({row.assignment_id for row in self.assignments}) != len(self.assignments):
            raise ValueError("Assignment IDs must be unique.")
        assignments = {row.assignment_id: row for row in self.assignments}
        if any(type(row) is not ScheduledLesson for row in self.protected_lessons):
            raise ValueError("Protected lessons must be ScheduledLesson values.")
        if any(type(row) is not ScheduledLesson for row in self.baseline_lessons):
            raise ValueError("Baseline lessons must be ScheduledLesson values.")
        if any(type(row) is not RecoveryAllocation for row in self.reservations):
            raise ValueError("Reservations must be RecoveryAllocation values.")
        _validate_executed_minutes(assignments, self.executed_minutes)
        _validate_protected_lessons(self.protected_lessons, assignments, self.executed_minutes)
        _validate_baseline_lessons(self.baseline_lessons, assignments)
        if type(self.unavailable) is not tuple or any(
            type(row) is not Unavailability for row in self.unavailable
        ):
            raise ValueError("Unavailability must be a tuple of Unavailability values.")
        if type(self.soft_unavailable) is not tuple or any(
            type(row) is not Unavailability for row in self.soft_unavailable
        ):
            raise ValueError("Soft unavailability must be a tuple of Unavailability values.")
        if type(self.role_unavailable) is not tuple or any(
            type(row) is not Unavailability for row in self.role_unavailable
        ):
            raise ValueError("Role unavailability must be a tuple of Unavailability values.")
        if type(self.teacher_lunch_blocks) is not tuple or any(
            type(row) is not Unavailability for row in self.teacher_lunch_blocks
        ):
            raise ValueError("Teacher lunch blocks must be a tuple of Unavailability values.")
        if any(type(day) is not date for day in self.blocked_dates):
            raise ValueError("Blocked dates must be dates.")
        if any(type(class_id) is not int or class_id <= 0 for class_id in self.class_blocked_dates):
            raise ValueError("Class-blocked dates must be keyed by positive class IDs.")
        if any(
            any(type(day) is not date for day in days) for days in self.class_blocked_dates.values()
        ):
            raise ValueError("Class-blocked dates must be dates.")
        if any(type(day) is not date for day in self.protected_dates):
            raise ValueError("Protected dates must be dates.")
        if self.now_utc is not None and (
            type(self.now_utc) is not datetime or self.now_utc.utcoffset() != timedelta(0)
        ):
            raise ValueError("The reference instant must be UTC with timezone.")
        if self.active_version_id is not None and (
            type(self.active_version_id) is not int or self.active_version_id <= 0
        ):
            raise ValueError("The active version ID must be positive when present.")
        if self.lunch_rule is not None and type(self.lunch_rule) is not LunchRule:
            raise ValueError("The lunch rule must be a LunchRule when present.")
        if self.priority_weights is not None and type(self.priority_weights) is not PriorityWeights:
            raise ValueError("Priority weights must be PriorityWeights when present.")
        if self.authorized_after_preferred_class_ids is not None:
            if type(self.authorized_after_preferred_class_ids) is not frozenset:
                raise ValueError(
                    "Authorized after-preferred class IDs must be a frozenset or None."
                )
            if any(
                type(class_id) is not int or class_id <= 0
                for class_id in self.authorized_after_preferred_class_ids
            ):
                raise ValueError("Authorized after-preferred class IDs must be positive integers.")
        if type(self.teacher_presence) is not tuple or any(
            type(row) is not TeacherPresenceRule for row in self.teacher_presence
        ):
            raise ValueError("Teacher presence must be a tuple of TeacherPresenceRule values.")
        presence_ids = [row.teacher_id for row in self.teacher_presence]
        if len(set(presence_ids)) != len(presence_ids):
            raise ValueError("Teacher presence rules must be unique per teacher.")
        if presence_ids != sorted(presence_ids):
            raise ValueError("Teacher presence rules must be ordered by teacher ID.")
        if any(row.is_default for row in self.teacher_presence):
            raise ValueError("Only non-default presence rules belong to a snapshot.")
        if any(type(identity) is not int or identity <= 0 for identity in self.reserved_lesson_ids):
            raise ValueError("Reserved lesson identities must be positive integers.")
        if type(self.inactive_teacher_ids) is not frozenset:
            raise ValueError("Inactive teacher IDs must be a frozenset.")
        if any(
            type(teacher_id) is not int or teacher_id <= 0
            for teacher_id in self.inactive_teacher_ids
        ):
            raise ValueError("Inactive teacher IDs must be positive integers.")
        if any(
            type(teacher_id) is not int or teacher_id <= 0 or type(day) is not date
            for teacher_id, day in self.teacher_lunch_days
        ):
            raise ValueError("Teacher lunch days must be (teacher ID, date) pairs.")
        _validate_building_map(self.class_building_ids, "Class building IDs")
        _validate_building_map(self.room_building, "Room buildings")
        _validate_building_map(self.building_grid, "Building grids")
        if type(self.class_building_days) is not tuple or any(
            type(row) is not ClassBuildingDayRule for row in self.class_building_days
        ):
            raise ValueError("Class building days must be a tuple of ClassBuildingDayRule values.")
        if type(self.travel_minutes) is not int or self.travel_minutes < 0:
            raise ValueError("Travel minutes must be a nonnegative integer.")
        if type(self.role_weeks_per_year) is not int or self.role_weeks_per_year <= 0:
            raise ValueError("Role weeks per year must be a positive integer.")
        if type(self.role_margin_percent) is not int or not 0 <= self.role_margin_percent <= 100:
            raise ValueError("The role margin must be between 0 and 100 percent.")
        if type(self.teacher_roles) is not tuple or any(
            type(row) is not TeacherRole for row in self.teacher_roles
        ):
            raise ValueError("Teacher roles must be a tuple of TeacherRole values.")
        if type(self.protected_role_slots) is not tuple or any(
            type(row) is not ProtectedRoleSlot for row in self.protected_role_slots
        ):
            raise ValueError("Protected role slots must be a tuple of ProtectedRoleSlot values.")
        if type(self.teacher_meetings) is not tuple or any(
            type(row) is not TeacherMeeting for row in self.teacher_meetings
        ):
            raise ValueError("Teacher meetings must be a tuple of TeacherMeeting values.")
        claim_ids = {claim_id for claim_id, _ in self.open_debt_minutes.items()}
        if claim_ids != set(self.claim_assignments):
            raise ValueError("Every open debt claim needs its assignment.")
        if any(
            type(claim_id) is not int or minutes < 0
            for claim_id, minutes in self.open_debt_minutes.items()
        ):
            raise ValueError("Open debt must be nonnegative minutes keyed by claim ID.")
        _validate_accountability(
            assignments, self.claim_assignments, self.open_debt_minutes, self.reservations
        )
        _validate_precedences(assignments, self.precedences)
        _validate_claim_classes(assignments, self.claim_assignments, self.claim_classes)
        object.__setattr__(self, "executed_minutes", _frozen_nested(self.executed_minutes))
        object.__setattr__(self, "open_debt_minutes", _frozen_flat(self.open_debt_minutes))
        object.__setattr__(self, "claim_assignments", _frozen_flat(self.claim_assignments))
        object.__setattr__(self, "precedences", tuple(self.precedences))
        object.__setattr__(self, "claim_classes", _frozen_flat(self.claim_classes))
        object.__setattr__(self, "assignments", tuple(self.assignments))
        object.__setattr__(self, "protected_lessons", tuple(self.protected_lessons))
        object.__setattr__(self, "baseline_lessons", tuple(self.baseline_lessons))
        object.__setattr__(self, "reservations", tuple(self.reservations))
        object.__setattr__(self, "blocked_dates", frozenset(self.blocked_dates))
        object.__setattr__(self, "protected_dates", frozenset(self.protected_dates))
        object.__setattr__(self, "reserved_lesson_ids", frozenset(self.reserved_lesson_ids))
        object.__setattr__(self, "inactive_teacher_ids", frozenset(self.inactive_teacher_ids))
        object.__setattr__(self, "teacher_presence", tuple(self.teacher_presence))
        object.__setattr__(
            self,
            "_lunch_dispensed_teacher_ids",
            frozenset(rule.teacher_id for rule in self.teacher_presence if not rule.lunch_required),
        )
        object.__setattr__(
            self, "class_building_ids", MappingProxyType(dict(self.class_building_ids))
        )
        object.__setattr__(self, "class_building_days", tuple(self.class_building_days))
        object.__setattr__(self, "room_building", MappingProxyType(dict(self.room_building)))
        object.__setattr__(self, "building_grid", MappingProxyType(dict(self.building_grid)))
        object.__setattr__(self, "shared_room_ids", frozenset(self.shared_room_ids))
        object.__setattr__(
            self,
            "class_blocked_dates",
            MappingProxyType(
                {class_id: frozenset(days) for class_id, days in self.class_blocked_dates.items()}
            ),
        )
        object.__setattr__(self, "_unavailable_days", _unavailability_days(self.unavailable))
        object.__setattr__(self, "_assignments_by_id", MappingProxyType(assignments))
        protected_days: dict[date, list[ScheduledLesson]] = {}
        for lesson in self.protected_lessons:
            protected_days.setdefault(lesson.period.school_date, []).append(lesson)
        object.__setattr__(
            self,
            "_protected_days",
            MappingProxyType({day: tuple(rows) for day, rows in protected_days.items()}),
        )
        object.__setattr__(
            self, "_soft_unavailable_days", _unavailability_days(self.soft_unavailable)
        )
        object.__setattr__(
            self, "_role_unavailable_days", _unavailability_days(self.role_unavailable)
        )
        object.__setattr__(
            self, "_teacher_lunch_blocks", _unavailability_days(self.teacher_lunch_blocks)
        )
        slots_by_teacher: dict[int, list[ProtectedRoleSlot]] = defaultdict(list)
        for slot in self.protected_role_slots:
            slots_by_teacher[slot.teacher_id].append(slot)
        object.__setattr__(
            self,
            "_role_slots_by_teacher",
            MappingProxyType({key: tuple(rows) for key, rows in slots_by_teacher.items()}),
        )
        meetings_by_teacher_day: dict[tuple[int, date], list[TeacherMeeting]] = defaultdict(list)
        for meeting in self.teacher_meetings:
            meetings_by_teacher_day[(meeting.teacher_id, meeting.school_date)].append(meeting)
        object.__setattr__(
            self,
            "_meetings_by_teacher_day",
            MappingProxyType({key: tuple(rows) for key, rows in meetings_by_teacher_day.items()}),
        )
        slots_by_weekday: dict[int, list[tuple[int, int, int | None]]] = defaultdict(list)
        for slot in self.grid_slots:
            slots_by_weekday[slot.day_of_week].append(
                (
                    slot.start_local.hour * 60 + slot.start_local.minute,
                    slot.end_local.hour * 60 + slot.end_local.minute,
                    slot.building_id,
                )
            )
        object.__setattr__(
            self,
            "_grid_intervals_by_weekday",
            MappingProxyType({key: tuple(rows) for key, rows in slots_by_weekday.items()}),
        )
        object.__setattr__(
            self,
            "_day_grids",
            MappingProxyType(
                {
                    day: DayGrid(slot for slot in self.grid_slots if slot.day_of_week == day)
                    for day in slots_by_weekday
                }
            ),
        )

        object.__setattr__(
            self, "grid_has_buildings", any(s.building_id is not None for s in self.grid_slots)
        )
        # Derived values of a periods tuple; a ``replace``d snapshot starts empty.
        object.__setattr__(self, "_period_memo", deque(maxlen=4))
        object.__setattr__(self, "_memo", {})

    def memoized[T](self, compute: Callable[[PlanningSnapshot], T]) -> T:
        """``compute(self)``, computed once per snapshot."""
        if compute not in self._memo:
            self._memo[compute] = compute(self)
        return self._memo[compute]

    def memoized_for_periods(
        self,
        periods: tuple[Period, ...],
        compute: Callable[[PlanningSnapshot, tuple[Period, ...]], tuple[Period, ...]],
    ) -> tuple[Period, ...]:
        """``compute(self, periods)``, kept for the last few periods tuples by identity."""
        for key, value in tuple(self._period_memo):
            if key is periods:
                return value
        value = compute(self, periods)
        if type(periods) is tuple:
            self._period_memo.append((periods, value))
        return value

    def on_grid(self, period: Period) -> bool:
        """Whether some grid slot is this period, as ``GridSlot.matches`` decides it."""
        start, end = _minute_of_day(period.start_local), _minute_of_day(period.end_local)
        return any(
            slot_start == start
            and slot_end == end
            and (building is None or period.building_id is None or building == period.building_id)
            for slot_start, slot_end, building in self._grid_intervals_by_weekday.get(
                period.school_date.weekday(), ()
            )
        )

    def day_grid(self, weekday: int) -> DayGrid:
        return self._day_grids.get(weekday) or DayGrid()

    @property
    def grid_weekdays(self) -> frozenset[int]:
        return frozenset(slot.day_of_week for slot in self.grid_slots)

    def teacher_is_inactive(self, teacher_id: int | None) -> bool:
        """True when the teacher cannot teach; their assignments are never scheduled (W01)."""
        return teacher_id is not None and teacher_id in self.inactive_teacher_ids

    @property
    def lunch_dispensed_teacher_ids(self) -> frozenset[int]:
        """Teachers whose presence rule dispenses the school lunch break (D06)."""
        return self._lunch_dispensed_teacher_ids

    def lunch_waived(self, teacher_id: int, school_date: date) -> bool:
        """True when the school lunch window does not apply to this teacher on this date.

        The teacher either dispenses lunch (D06) or chose their own lunch interval
        for the day (W08); that interval is already forbidden in ``unavailable``.
        """
        return (teacher_id, school_date) in self.teacher_lunch_days or (
            teacher_id in self.lunch_dispensed_teacher_ids
        )

    def class_building_on(self, class_id: int, day: date) -> int | None:
        return building_of_class_on(
            self.class_building_days, self.class_building_ids, class_id, day
        )

    def grid_building_for_class_on(self, class_id: int, day: date) -> int | None:
        """Building whose grid the class follows on the date.

        An exterior venue without its own grid uses its home building's grid (F3-D05).
        """
        building_id = self.class_building_on(class_id, day)
        if building_id is None:
            return None
        if building_id in self.building_grid:
            return self.building_grid[building_id]
        if not self.building_grid:
            return building_id
        home = self.class_building_ids.get(class_id)
        if home is None:
            return building_id
        return self.building_grid.get(home, home)

    def blocked_on(self, class_id: int, school_date: date) -> bool:
        """True when the school or this class has no lessons on the date."""
        return school_date in self.blocked_dates or school_date in self.class_blocked_dates.get(
            class_id, ()
        )

    def executed_for(self, assignment_id: int) -> Mapping[int, int]:
        return self.executed_minutes.get(assignment_id, MappingProxyType({}))

    def assignment_for(self, assignment_id: int) -> Assignment | None:
        return self._assignments_by_id.get(assignment_id)

    def protected_on(self, school_date: date) -> tuple[ScheduledLesson, ...]:
        return self._protected_days.get(school_date, ())

    def hard_unavailable_on(
        self, resource_type: UnavailableResource, resource_id: int, school_date: date
    ) -> tuple[Unavailability, ...]:
        return self._unavailable_days.get((resource_type.value, resource_id, school_date), ())

    def soft_unavailable_on(
        self, resource_type: UnavailableResource, resource_id: int, school_date: date
    ) -> tuple[Unavailability, ...]:
        return self._soft_unavailable_days.get((resource_type.value, resource_id, school_date), ())

    def role_unavailable_on(
        self, resource_type: UnavailableResource, resource_id: int, school_date: date
    ) -> tuple[Unavailability, ...]:
        return self._role_unavailable_days.get((resource_type.value, resource_id, school_date), ())

    def teacher_lunch_on(self, teacher_id: int, school_date: date) -> tuple[Unavailability, ...]:
        """The teacher's own lunch intervals on the date (W08).

        A snapshot built by hand may list only ``teacher_lunch_days`` and keep the
        interval in ``unavailable``; a loaded snapshot carries the explicit blocks.
        """
        rows = self._teacher_lunch_blocks.get(
            (UnavailableResource.TEACHER.value, teacher_id, school_date), ()
        )
        if rows or (teacher_id, school_date) not in self.teacher_lunch_days:
            return rows
        return self.hard_unavailable_on(UnavailableResource.TEACHER, teacher_id, school_date)

    def teacher_lunch_intervals(
        self, teacher_id: int, school_date: date
    ) -> tuple[tuple[int, int], ...]:
        """Own lunch intervals of a teacher day in local minutes from midnight."""
        return tuple(
            (
                row.period.start_local.hour * 60 + row.period.start_local.minute,
                row.period.end_local.hour * 60 + row.period.end_local.minute,
            )
            for row in self.teacher_lunch_on(teacher_id, school_date)
        )

    def protected_role_slots_for(self, teacher_id: int) -> tuple[ProtectedRoleSlot, ...]:
        return self._role_slots_by_teacher.get(teacher_id, ())

    def teacher_meetings_on(self, teacher_id: int, school_date: date) -> tuple[TeacherMeeting, ...]:
        return self._meetings_by_teacher_day.get((teacher_id, school_date), ())

    def teacher_forbidden(self, teacher_id: int, period: Period) -> bool:
        """True when a protected role slot or a meeting forbids teaching the period."""
        return period_forbidden(
            teacher_id,
            period,
            self.protected_role_slots_for(teacher_id),
            self.teacher_meetings_on(teacher_id, period.school_date),
        )

    def _teacher_forbidden_intervals_on(
        self, teacher_id: int, school_date: date
    ) -> tuple[tuple[int, int, int | None], ...]:
        """Local-minute intervals the teacher cannot teach on the date (W22).

        Building-scoped unavailability keeps its building; teacher-wide facts
        (own lunch, protected role slots, meetings) apply to every building.
        """
        intervals: list[tuple[int, int, int | None]] = []
        for row in self.hard_unavailable_on(UnavailableResource.TEACHER, teacher_id, school_date):
            intervals.append(
                (
                    row.period.start_local.hour * 60 + row.period.start_local.minute,
                    row.period.end_local.hour * 60 + row.period.end_local.minute,
                    row.period.building_id,
                )
            )
        intervals.extend(
            (start, end, None)
            for start, end in self.teacher_lunch_intervals(teacher_id, school_date)
        )
        for slot in self.protected_role_slots_for(teacher_id):
            if slot.applies_on(school_date):
                start, end = slot.interval
                intervals.append((start, end, None))
        for meeting in self.teacher_meetings_on(teacher_id, school_date):
            start, end = meeting.interval
            intervals.append((start, end, None))
        return tuple(intervals)

    def teacher_available_minutes(self, teacher_id: int, iso_year: int, iso_week: int) -> int:
        """Union of grid minutes in the ISO week that the teacher may teach (W22).

        The planned periods stop at the preferred end date for complete
        generation without deadline authorizations; adaptive recovery and
        authorized classes plan through the hard end date.
        """
        end_date = (
            self.hard_end_date
            if self.strategy is SchedulingStrategy.ADAPTIVE_RECOVERY
            or bool(self.authorized_after_preferred_class_ids)
            else self.preferred_end_date
        )
        return role_available_minutes(
            iso_year,
            iso_week,
            grid_intervals_by_weekday=self._grid_intervals_by_weekday,
            blocked_dates=self.blocked_dates,
            origin=self.origin,
            hard_end_date=end_date,
            forbidden_intervals=lambda day: self._teacher_forbidden_intervals_on(teacher_id, day),
        )

    def weekly_teaching_cap(self, teacher_id: int, iso_year: int, iso_week: int) -> int | None:
        """Weekly lesson cap of the teacher, or None when the teacher has no role."""
        reserved = non_yielding_minutes(
            teacher_id,
            self.teacher_roles,
            self.teacher_meetings,
            iso_year,
            iso_week,
            weeks_per_year=self.role_weeks_per_year,
            margin_percent=self.role_margin_percent
            if self.school_rules is None
            else self.school_rules.margin_percent(
                teacher_id, iso_year, iso_week, self.role_margin_percent
            ),
        )
        if reserved is None:
            return None
        available = self.teacher_available_minutes(teacher_id, iso_year, iso_week)
        return max(0, available - reserved)

    def teaching_cap_for_period(self, teacher_id: int, period: Period) -> int | None:
        iso_year, iso_week = iso_week_of(period.school_date)
        return self.weekly_teaching_cap(teacher_id, iso_year, iso_week)

    def assignment_end_date(self, assignment: Assignment) -> date:
        """Latest school date allowed for editable lessons of this assignment."""
        if self.authorized_after_preferred_class_ids is None:
            return (
                self.preferred_end_date
                if self.strategy is SchedulingStrategy.COMPLETE_GENERATION
                else self.hard_end_date
            )
        if all(
            class_id in self.authorized_after_preferred_class_ids
            for class_id in assignment.class_ids
        ):
            return self.hard_end_date
        return self.preferred_end_date


@dataclass(frozen=True)
class CandidateSchedule:
    lessons: tuple[ScheduledLesson, ...]
    unplaced: tuple[UnplacedModule, ...] = ()

    def __post_init__(self) -> None:
        if type(self.lessons) is not tuple:
            raise ValueError("Candidate lessons must be a tuple.")
        if type(self.unplaced) is not tuple or any(
            type(item) is not UnplacedModule for item in self.unplaced
        ):
            raise ValueError("Candidate unplaced modules must be a tuple of UnplacedModule values.")
        keys = [(item.assignment_id, item.module_id) for item in self.unplaced]
        if len(set(keys)) != len(keys):
            raise ValueError("Candidate unplaced modules must be unique per assignment and module.")


def incomplete_class_ids(
    snapshot: PlanningSnapshot, candidate: CandidateSchedule
) -> tuple[int, ...]:
    """Sorted class IDs belonging to any assignment with unplaced minutes."""
    classes: set[int] = set()
    for entry in candidate.unplaced:
        assignment = snapshot.assignment_for(entry.assignment_id)
        if assignment is not None:
            classes.update(assignment.class_ids)
    return tuple(sorted(classes))
