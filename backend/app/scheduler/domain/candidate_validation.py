"""Independent verification of a materialized v1 candidate schedule.

The validator never consults solver variables or model construction. It only
recomputes coverage, references, resources, dates, editable window, stability,
modular chronology, debt reservations and basic metrics from the snapshot and
the candidate.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from itertools import combinations

from app.scheduler.domain.block_shape import BlockLimits, block_breaches
from app.scheduler.domain.calendar import Period, normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    LessonInterval,
    PlanningSnapshot,
    ScheduledLesson,
    UnavailableResource,
    UnplacedModule,
    continuous_break_minutes,
    day_timeline,
    incomplete_class_ids,
)
from app.scheduler.domain.capacity import (
    period_in_building,
    protected_credit_minutes,
    residual_minutes,
    rooms_for,
)
from app.scheduler.domain.class_day_shape import (
    DayShape,
    Interval,
    compliant_day_possible,
    day_complies,
    day_reasons,
)
from app.scheduler.domain.pins import booked_intervals, is_pinned
from app.scheduler.domain.role_capacity import iso_week_of
from app.scheduler.domain.rule_primitives import TeacherWeekLimit
from app.scheduler.domain.subject_gate import given_on
from app.scheduler.domain.teacher_limits import TeacherWeeks
from app.scheduler.domain.teacher_presence import PresenceLesson, teacher_day_complies
from app.scheduler.domain.travel import (
    building_switches,
    class_travel_forbids,
    day_travel_violation,
    lesson_building,
    travel_occupied_options,
)

VALIDATOR_VERSION = "v23"


class ValidationViolationCode(StrEnum):
    DUPLICATE_IDENTITY = "DUPLICATE_IDENTITY"
    BLOCK_SHAPE = "BLOCK_SHAPE"
    CONCENTRATION_ORDER = "CONCENTRATION_ORDER"
    UNKNOWN_ASSIGNMENT = "UNKNOWN_ASSIGNMENT"
    ASSIGNMENT_RESOURCE_MISMATCH = "ASSIGNMENT_RESOURCE_MISMATCH"
    INACTIVE_TEACHER = "INACTIVE_TEACHER"
    INELIGIBLE_ROOM = "INELIGIBLE_ROOM"
    OUT_OF_CALENDAR = "OUT_OF_CALENDAR"
    NOT_IN_GRID = "NOT_IN_GRID"
    EDITABLE_WINDOW_VIOLATION = "EDITABLE_WINDOW_VIOLATION"
    RESOURCE_UNAVAILABLE = "RESOURCE_UNAVAILABLE"
    RESOURCE_CONFLICT = "RESOURCE_CONFLICT"
    COVERAGE_MISMATCH = "COVERAGE_MISMATCH"
    MODULE_MISMATCH = "MODULE_MISMATCH"
    PARTIAL_CREDIT_VIOLATION = "PARTIAL_CREDIT_VIOLATION"
    SLICE_MISMATCH = "SLICE_MISMATCH"
    PROTECTED_LESSON_CHANGED = "PROTECTED_LESSON_CHANGED"
    RESERVATION_UNKNOWN_LESSON = "RESERVATION_UNKNOWN_LESSON"
    RESERVATION_OVERFLOW = "RESERVATION_OVERFLOW"
    RESERVATION_VERSION_MISMATCH = "RESERVATION_VERSION_MISMATCH"
    RESERVATION_ASSIGNMENT_MISMATCH = "RESERVATION_ASSIGNMENT_MISMATCH"
    RESERVATION_DUPLICATE = "RESERVATION_DUPLICATE"
    DEBT_OVERFLOW = "DEBT_OVERFLOW"
    LUNCH_BREAK_VIOLATION = "LUNCH_BREAK_VIOLATION"
    TEACHER_PRESENCE_VIOLATION = "TEACHER_PRESENCE_VIOLATION"
    PRECEDENCE_VIOLATION = "PRECEDENCE_VIOLATION"
    TRAVEL_VIOLATION = "TRAVEL_VIOLATION"
    ROLE_CAPACITY = "ROLE_CAPACITY"
    CLASS_HOUR_LIMIT = "CLASS_HOUR_LIMIT"
    TEACHER_HOUR_LIMIT = "TEACHER_HOUR_LIMIT"
    TEACHER_DAY_LIMIT = "TEACHER_DAY_LIMIT"
    SHORT_DAY = "SHORT_DAY"
    CLASS_LUNCH = "CLASS_LUNCH"
    MODULE_HOLD = "MODULE_HOLD"
    SIMULTANEOUS_LIMIT = "SIMULTANEOUS_LIMIT"


@dataclass(frozen=True)
class ValidationViolation:
    code: ValidationViolationCode
    message: str
    assignment_id: int | None = None
    lesson_id: int | None = None
    resource_type: str | None = None
    resource_id: int | None = None


@dataclass(frozen=True)
class ValidationReport:
    validator_version: str
    violations: tuple[ValidationViolation, ...]
    credited_minutes: Mapping[int, int]
    completion_dates: Mapping[int, date] = field(default_factory=dict)
    total_credit_minutes: int = 0

    @property
    def valid(self) -> bool:
        return not self.violations


def _ordered_lessons(lessons: Sequence[ScheduledLesson]) -> list[ScheduledLesson]:
    return sorted(
        lessons,
        key=lambda lesson: (lesson.period.school_date, lesson.period.start_local, lesson.lesson_id),
    )


def _teacher_for(lesson: ScheduledLesson, assignment: Assignment) -> int:
    return lesson.teacher_id if lesson.teacher_id is not None else assignment.teacher_id


def _has_started(snapshot: PlanningSnapshot, lesson: ScheduledLesson) -> bool:
    return snapshot.now_utc is not None and lesson.period.start_utc <= snapshot.now_utc


def _physically_protected(snapshot: PlanningSnapshot, lesson: ScheduledLesson) -> bool:
    return lesson.period.school_date in snapshot.protected_dates or _has_started(snapshot, lesson)


def _hard_availability_applies(
    snapshot: PlanningSnapshot, lesson: ScheduledLesson, protected_ids: frozenset[int]
) -> bool:
    """Availability declared after a protected lesson started never applies to it."""
    return lesson.lesson_id not in protected_ids or not _has_started(snapshot, lesson)


def _executed_or_fail(
    snapshot: PlanningSnapshot,
    assignment: Assignment,
    violations: list[ValidationViolation],
) -> dict[int, int] | None:
    executed = dict(snapshot.executed_for(assignment.assignment_id))
    known = {module.module_id for module in assignment.modules}
    if set(executed) - known:
        violations.append(
            ValidationViolation(
                ValidationViolationCode.COVERAGE_MISMATCH,
                "Executed progress references an unknown module.",
                assignment_id=assignment.assignment_id,
            )
        )
        return None
    for module in assignment.modules:
        minutes = executed.get(module.module_id, 0)
        if type(minutes) is not int or minutes < 0 or minutes > module.required_minutes:
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.COVERAGE_MISMATCH,
                    "Executed minutes are outside the module requirement.",
                    assignment_id=assignment.assignment_id,
                )
            )
            return None
    return executed


def _check_slices(
    assignment: Assignment,
    lesson: ScheduledLesson,
    violations: list[ValidationViolation],
) -> None:
    modules = {module.module_id: module for module in assignment.modules}
    if any(slice_.lesson_id != lesson.lesson_id for slice_ in lesson.slices):
        violations.append(
            ValidationViolation(
                ValidationViolationCode.SLICE_MISMATCH,
                "A modular slice references another lesson.",
                assignment_id=assignment.assignment_id,
                lesson_id=lesson.lesson_id,
            )
        )
    module_ids = [slice_.module_id for slice_ in lesson.slices]
    if len(set(module_ids)) != len(module_ids):
        violations.append(
            ValidationViolation(
                ValidationViolationCode.SLICE_MISMATCH,
                "A lesson cannot hold two slices of the same module.",
                assignment_id=assignment.assignment_id,
                lesson_id=lesson.lesson_id,
            )
        )
    for slice_ in lesson.slices:
        module = modules.get(slice_.module_id)
        if (
            module is None
            or slice_.offset_minutes + slice_.credit_minutes > module.required_minutes
        ):
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.SLICE_MISMATCH,
                    "A modular slice leaves its assignment module.",
                    assignment_id=assignment.assignment_id,
                    lesson_id=lesson.lesson_id,
                )
            )
    if sum(slice_.credit_minutes for slice_ in lesson.slices) != lesson.credit_minutes:
        violations.append(
            ValidationViolation(
                ValidationViolationCode.SLICE_MISMATCH,
                "Lesson slices do not sum to the lesson curricular credit.",
                assignment_id=assignment.assignment_id,
                lesson_id=lesson.lesson_id,
            )
        )


def _check_curriculum(
    snapshot: PlanningSnapshot,
    assignment: Assignment,
    lessons: Sequence[ScheduledLesson],
    violations: list[ValidationViolation],
    *,
    unplaced: Sequence[UnplacedModule] = (),
) -> None:
    modules = sorted(assignment.modules, key=lambda module: module.sequence)
    executed = _executed_or_fail(snapshot, assignment, violations)
    if executed is None:
        return
    required = {module.module_id: module.required_minutes for module in modules}
    unplaced_by_module: dict[int, int] = {}
    for entry in unplaced:
        if entry.module_id not in required:
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.MODULE_MISMATCH,
                    "An unplaced module entry references an unknown module.",
                    assignment_id=assignment.assignment_id,
                )
            )
            continue
        unplaced_by_module[entry.module_id] = entry.minutes
    cursor = {module.module_id: executed.get(module.module_id, 0) for module in modules}
    if any(cursor[module_id] > required[module_id] for module_id in required):
        violations.append(
            ValidationViolation(
                ValidationViolationCode.COVERAGE_MISMATCH,
                "Executed minutes exceed the module requirement.",
                assignment_id=assignment.assignment_id,
            )
        )
        return
    frontier = 0
    sequence = {module.module_id: module.sequence for module in modules}

    def advance() -> None:
        nonlocal frontier
        while (
            frontier < len(modules)
            and cursor[modules[frontier].module_id] == required[modules[frontier].module_id]
        ):
            frontier += 1

    advance()
    for lesson in _ordered_lessons(lessons):
        for slice_ in sorted(
            lesson.slices,
            key=lambda row: (sequence.get(row.module_id, 1 << 30), row.offset_minutes),
        ):
            if frontier >= len(modules):
                violations.append(
                    ValidationViolation(
                        ValidationViolationCode.MODULE_MISMATCH,
                        "The candidate credits more curriculum than the assignment requires.",
                        assignment_id=assignment.assignment_id,
                        lesson_id=lesson.lesson_id,
                    )
                )
                break
            module = modules[frontier]
            if (
                slice_.module_id != module.module_id
                or slice_.offset_minutes != cursor[module.module_id]
            ):
                violations.append(
                    ValidationViolation(
                        ValidationViolationCode.MODULE_MISMATCH,
                        "Curricular slices do not follow module chronology.",
                        assignment_id=assignment.assignment_id,
                        lesson_id=lesson.lesson_id,
                    )
                )
                continue
            cursor[module.module_id] += slice_.credit_minutes
            if cursor[module.module_id] > required[module.module_id]:
                violations.append(
                    ValidationViolation(
                        ValidationViolationCode.MODULE_MISMATCH,
                        "Curricular slices exceed the module requirement.",
                        assignment_id=assignment.assignment_id,
                        lesson_id=lesson.lesson_id,
                    )
                )
                return
            advance()
    for module in modules:
        leftover = unplaced_by_module.get(module.module_id, 0)
        if cursor[module.module_id] + leftover != module.required_minutes:
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.MODULE_MISMATCH,
                    "Curricular slices and unplaced minutes do not cover the module requirement.",
                    assignment_id=assignment.assignment_id,
                )
            )
            return


def _check_partial_credit(
    lessons: Sequence[ScheduledLesson],
    protected_ids: frozenset[int],
    violations: list[ValidationViolation],
    *,
    has_unplaced: bool = False,
) -> None:
    editable = [
        lesson for lesson in _ordered_lessons(lessons) if lesson.lesson_id not in protected_ids
    ]
    for lesson in editable if has_unplaced else editable[:-1]:
        if lesson.credit_minutes != lesson.period.duration_minutes:
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.PARTIAL_CREDIT_VIOLATION,
                    "Only the last editable lesson of an assignment may be partial.",
                    assignment_id=lesson.assignment_id,
                    lesson_id=lesson.lesson_id,
                )
            )


def _physical_key(lesson: ScheduledLesson) -> tuple:
    return (
        lesson.assignment_id,
        lesson.period.school_date,
        lesson.period.start_local,
        lesson.period.end_local,
        lesson.period.timezone_name,
        lesson.room_id,
        lesson.credit_minutes,
        lesson.source_lesson_id,
        lesson.teacher_id,
        lesson.class_ids,
    )


def _local_minutes(value) -> int:
    return value.hour * 60 + value.minute


def _free_interval(intervals: Sequence[tuple[int, int]], start: int, end: int) -> bool:
    return all(not (left < end and start < right) for left, right in intervals)


def _check_lunch(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    violations: list[ValidationViolation],
) -> None:
    """Reject any class or teacher without a continuous break inside the window.

    The lunch turns of a building replace the window for its classes (W07).

    A teacher whose presence rule dispenses the lunch break is exempt. A teacher
    who chose their own lunch for that day (W08) keeps that break whole: on a
    travel day the chosen interval must stay clear of lessons and of one travel
    placement. Travel may happen before or after lunch (F3-R03). Classes always
    keep the school lunch rule (D06).
    """
    rule = snapshot.lunch_rule
    if rule is None:
        return
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    occupied: dict[tuple[str, int, date], list[tuple[int, int]]] = defaultdict(list)
    teacher_lessons: dict[tuple[int, date], list[ScheduledLesson]] = defaultdict(list)
    for lesson in candidate.lessons:
        assignment = assignments.get(lesson.assignment_id)
        if assignment is None:
            continue
        teacher_id = lesson.teacher_id if lesson.teacher_id is not None else assignment.teacher_id
        interval = (
            _local_minutes(lesson.period.start_local),
            _local_minutes(lesson.period.end_local),
        )
        for class_id in assignment.class_ids:
            if not _has_lunch_turns(snapshot, class_id, lesson.period.school_date):
                occupied[("class", class_id, lesson.period.school_date)].append(interval)
        occupied[("teacher", teacher_id, lesson.period.school_date)].append(interval)
        teacher_lessons[(teacher_id, lesson.period.school_date)].append(lesson)
    for (resource_type, resource_id, school_date), intervals in sorted(occupied.items()):
        if resource_type == "teacher":
            if resource_id in snapshot.lunch_dispensed_teacher_ids:
                continue
            lessons = teacher_lessons[(resource_id, school_date)]
            options = travel_occupied_options(snapshot, lessons)
            if (resource_id, school_date) in snapshot.teacher_lunch_days:
                own = snapshot.teacher_lunch_intervals(resource_id, school_date)
                ok = (
                    not own
                    or not building_switches(snapshot, lessons)
                    or any(
                        _free_interval(intervals, start, end)
                        and any(_free_interval(option, start, end) for option in options)
                        for start, end in own
                    )
                )
            else:
                ok = any(
                    continuous_break_minutes(intervals + list(option), rule) >= rule.minimum_minutes
                    for option in options
                )
        else:
            ok = continuous_break_minutes(intervals, rule) >= rule.minimum_minutes
        if not ok:
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.LUNCH_BREAK_VIOLATION,
                    "A resource has no continuous lunch break inside the window.",
                    resource_type=resource_type,
                    resource_id=resource_id,
                )
            )


def _check_teacher_presence(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    protected_ids: frozenset[int],
    violations: list[ValidationViolation],
) -> None:
    """Reject a teacher day that no free lunch choice splits into compliant presences.

    A presence with only protected lessons is exempt; a presence with at least one
    editable lesson counts every lesson, protected included (T04).
    """
    if not snapshot.teacher_presence:
        return
    rules = {row.teacher_id: row for row in snapshot.teacher_presence}
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    scheduled_by_teacher_day: dict[tuple[int, date], list[ScheduledLesson]] = defaultdict(list)
    for lesson in candidate.lessons:
        assignment = assignments.get(lesson.assignment_id)
        if assignment is None:
            continue
        teacher_id = _teacher_for(lesson, assignment)
        if teacher_id not in rules:
            continue
        scheduled_by_teacher_day[(teacher_id, lesson.period.school_date)].append(lesson)
    for (teacher_id, school_date), scheduled in sorted(
        scheduled_by_teacher_day.items(), key=lambda item: (item[0][0], item[0][1])
    ):
        rule = rules[teacher_id]
        lessons = [
            PresenceLesson(
                start_minute=_local_minutes(lesson.period.start_local),
                end_minute=_local_minutes(lesson.period.end_local),
                protected=lesson.lesson_id in protected_ids,
            )
            for lesson in scheduled
        ]
        if not teacher_day_complies(
            lessons,
            rule,
            lunch_rule=snapshot.lunch_rule,
            grid_slots=[
                slot.local_minutes
                for slot in day_timeline(
                    snapshot.day_grid(school_date.weekday()),
                    (LessonInterval.of(lesson.period) for lesson in scheduled),
                )
            ],
            own_lunch=snapshot.teacher_lunch_intervals(teacher_id, school_date),
            extra_occupied_options=travel_occupied_options(snapshot, scheduled),
        ):
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.TEACHER_PRESENCE_VIOLATION,
                    "A teacher presence breaks the school minimum or maximum gap.",
                    resource_type="teacher",
                    resource_id=teacher_id,
                )
            )


def _check_reservations(
    snapshot: PlanningSnapshot,
    lessons: Mapping[int, ScheduledLesson],
    violations: list[ValidationViolation],
) -> None:
    owners = {row.assignment_id: row for row in snapshot.assignments}
    reserved_lesson: dict[tuple[int, int | None], int] = defaultdict(int)
    reserved_claim: dict[int, int] = defaultdict(int)
    seen: set[tuple[int, int]] = set()
    for allocation in snapshot.reservations:
        lesson = lessons.get(allocation.lesson_id)
        if lesson is None:
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.RESERVATION_UNKNOWN_LESSON,
                    "A recovery reservation references an unknown lesson.",
                    lesson_id=allocation.lesson_id,
                )
            )
            continue
        if (
            snapshot.active_version_id is None
            or allocation.version_id != snapshot.active_version_id
        ):
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.RESERVATION_VERSION_MISMATCH,
                    "A recovery reservation belongs to another version.",
                    lesson_id=allocation.lesson_id,
                )
            )
        key = (allocation.lesson_id, allocation.claim_id)
        if key in seen:
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.RESERVATION_DUPLICATE,
                    "A recovery reservation is duplicated for its lesson and claim.",
                    lesson_id=allocation.lesson_id,
                )
            )
            continue
        seen.add(key)
        owner = owners.get(lesson.assignment_id)
        claim_class = snapshot.claim_classes.get(allocation.claim_id)
        if lesson.class_ids is not None:
            member_classes = lesson.class_ids
        elif owner is not None:
            member_classes = owner.class_ids
        else:
            member_classes = ()
        if claim_class is None and member_classes:
            claim_class = member_classes[0]
        if snapshot.claim_assignments.get(allocation.claim_id) != lesson.assignment_id or (
            claim_class is not None and claim_class not in member_classes
        ):
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.RESERVATION_ASSIGNMENT_MISMATCH,
                    "A recovery reservation does not belong to the lesson unit and class.",
                    lesson_id=allocation.lesson_id,
                )
            )
        reserved_lesson[(allocation.lesson_id, claim_class)] += allocation.minutes
        reserved_claim[allocation.claim_id] += allocation.minutes
    for (lesson_id, _), minutes in sorted(reserved_lesson.items(), key=lambda item: str(item[0])):
        if minutes > lessons[lesson_id].credit_minutes:
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.RESERVATION_OVERFLOW,
                    "Recovery reservations exceed the lesson curricular credit.",
                    lesson_id=lesson_id,
                )
            )
    for claim_id, minutes in sorted(reserved_claim.items()):
        if minutes > snapshot.open_debt_minutes.get(claim_id, 0):
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.DEBT_OVERFLOW,
                    "Recovery reservations exceed the open debt for their claim.",
                    lesson_id=None,
                )
            )


def lesson_violations(
    snapshot: PlanningSnapshot,
    lesson: ScheduledLesson,
    *,
    assignments: Mapping[int, Assignment] | None = None,
    protected_ids: frozenset[int] = frozenset(),
) -> tuple[ValidationViolation, ...]:
    """Per-lesson facts shared by candidate validation and baseline assessment.

    Coverage, chronology and partial-credit rules stay in :func:`validate_candidate`:
    a published baseline may be stale and is assessed without demanding completeness.
    """
    if assignments is None:
        assignments = {row.assignment_id: row for row in snapshot.assignments}
    violations: list[ValidationViolation] = []
    assignment = assignments.get(lesson.assignment_id)
    if assignment is None:
        violations.append(
            ValidationViolation(
                ValidationViolationCode.UNKNOWN_ASSIGNMENT,
                "A lesson references an assignment outside the snapshot.",
                lesson_id=lesson.lesson_id,
                assignment_id=lesson.assignment_id,
            )
        )
        return tuple(violations)
    teacher_id = _teacher_for(lesson, assignment)
    if lesson.lesson_id not in protected_ids and snapshot.teacher_is_inactive(teacher_id):
        violations.append(
            ValidationViolation(
                ValidationViolationCode.INACTIVE_TEACHER,
                "A new lesson is assigned to an inactive teacher.",
                assignment_id=assignment.assignment_id,
                lesson_id=lesson.lesson_id,
                resource_type="teacher",
                resource_id=teacher_id,
            )
        )
    if lesson.lesson_id not in protected_ids and (
        lesson.teacher_id not in (None, assignment.teacher_id)
        or (lesson.class_ids is not None and lesson.class_ids != assignment.class_ids)
    ):
        violations.append(
            ValidationViolation(
                ValidationViolationCode.ASSIGNMENT_RESOURCE_MISMATCH,
                "A new lesson changes the assigned teacher or classes.",
                assignment_id=assignment.assignment_id,
                lesson_id=lesson.lesson_id,
            )
        )
    if lesson.lesson_id not in protected_ids and lesson.room_id not in rooms_for(
        snapshot, assignment, lesson.period
    ):
        violations.append(
            ValidationViolation(
                ValidationViolationCode.INELIGIBLE_ROOM,
                "The lesson uses a room that is not eligible for its assignment.",
                assignment_id=assignment.assignment_id,
                lesson_id=lesson.lesson_id,
                resource_type="room",
                resource_id=lesson.room_id,
            )
        )
    limit = (
        snapshot.hard_end_date
        if lesson.lesson_id in protected_ids
        else snapshot.assignment_end_date(assignment)
    )
    if (
        lesson.period.timezone_name != snapshot.timezone_name
        or lesson.period.school_date < snapshot.origin
        or lesson.period.school_date > limit
        or any(
            snapshot.blocked_on(class_id, lesson.period.school_date)
            for class_id in assignment.class_ids
        )
    ):
        violations.append(
            ValidationViolation(
                ValidationViolationCode.OUT_OF_CALENDAR,
                "The lesson is outside the strategy calendar and date limits.",
                assignment_id=assignment.assignment_id,
                lesson_id=lesson.lesson_id,
            )
        )
    if lesson.lesson_id not in protected_ids and (
        not any(slot.matches(lesson.period) for slot in snapshot.grid_slots)
        or not period_in_building(snapshot, assignment, lesson.period)
    ):
        violations.append(
            ValidationViolation(
                ValidationViolationCode.NOT_IN_GRID,
                "The lesson period does not match any configured grid slot.",
                assignment_id=assignment.assignment_id,
                lesson_id=lesson.lesson_id,
            )
        )
    if lesson.lesson_id not in protected_ids and _physically_protected(snapshot, lesson):
        violations.append(
            ValidationViolation(
                ValidationViolationCode.EDITABLE_WINDOW_VIOLATION,
                "A new lesson falls inside the protected editable window.",
                assignment_id=assignment.assignment_id,
                lesson_id=lesson.lesson_id,
            )
        )
    resources = [(UnavailableResource.TEACHER, _teacher_for(lesson, assignment))]
    resources.extend((UnavailableResource.CLASS, class_id) for class_id in assignment.class_ids)
    resources.append((UnavailableResource.ROOM, lesson.room_id))
    reported: set[tuple[str, int]] = set()
    applicable = resources if _hard_availability_applies(snapshot, lesson, protected_ids) else []
    for resource_type, resource_id in applicable:
        if (resource_type.value, resource_id) in reported:
            continue
        if any(
            row.overlaps(lesson.period)
            for row in snapshot.hard_unavailable_on(
                resource_type, resource_id, lesson.period.school_date
            )
        ):
            reported.add((resource_type.value, resource_id))
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.RESOURCE_UNAVAILABLE,
                    "The lesson overlaps a declared resource unavailability.",
                    assignment_id=assignment.assignment_id,
                    lesson_id=lesson.lesson_id,
                    resource_type=resource_type.value,
                    resource_id=resource_id,
                )
            )
    if (
        applicable
        and snapshot.school_rules
        and snapshot.school_rules.blocks(assignment.assignment_id, lesson.period)
        and (UnavailableResource.TEACHER.value, teacher_id) not in reported
    ):
        reported.add((UnavailableResource.TEACHER.value, teacher_id))
        violations.append(
            ValidationViolation(
                ValidationViolationCode.RESOURCE_UNAVAILABLE,
                "The lesson falls in hours that a school rule forbids.",
                assignment_id=assignment.assignment_id,
                lesson_id=lesson.lesson_id,
                resource_type="teacher",
                resource_id=teacher_id,
            )
        )
    if applicable and snapshot.teacher_forbidden(teacher_id, lesson.period):
        key = (UnavailableResource.TEACHER.value, teacher_id)
        if key not in reported:
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.RESOURCE_UNAVAILABLE,
                    "The lesson overlaps a protected role or a meeting.",
                    assignment_id=assignment.assignment_id,
                    lesson_id=lesson.lesson_id,
                    resource_type="teacher",
                    resource_id=teacher_id,
                )
            )
    if (
        lesson.lesson_id not in protected_ids
        and not _has_started(snapshot, lesson)
        and snapshot.school_rules
    ):
        for hold in snapshot.school_rules.module_holds_on(
            assignment.assignment_id, lesson.period.school_date
        ):
            if any(slice_.module_id == hold.module_id for slice_ in lesson.slices):
                violations.append(
                    ValidationViolation(
                        ValidationViolationCode.MODULE_HOLD,
                        "The lesson credits a module held by a school rule on this date.",
                        assignment_id=assignment.assignment_id,
                        lesson_id=lesson.lesson_id,
                    )
                )
    _check_slices(assignment, lesson, violations)
    return tuple(violations)


def _check_precedences(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    protected_ids: frozenset[int],
    violations: list[ValidationViolation],
) -> None:
    """Every new lesson of the target starts after the last lesson of the source.

    Protected lessons of either unit are facts and are never reported: a
    published target lesson keeps its slot even when the source moved earlier.
    """
    if not snapshot.precedences:
        return
    by_assignment: dict[int, list[ScheduledLesson]] = defaultdict(list)
    for lesson in candidate.lessons:
        by_assignment[lesson.assignment_id].append(lesson)
    unplaced_assignments = {entry.assignment_id for entry in candidate.unplaced}
    for source, target in snapshot.precedences:
        if source in unplaced_assignments:
            for lesson in by_assignment.get(target, []):
                if lesson.lesson_id in protected_ids:
                    continue
                violations.append(
                    ValidationViolation(
                        ValidationViolationCode.PRECEDENCE_VIOLATION,
                        "A new lesson cannot be placed before an incomplete predecessor unit.",
                        assignment_id=target,
                        lesson_id=lesson.lesson_id,
                    )
                )
            continue
        source_lessons = by_assignment.get(source, [])
        if not source_lessons:
            continue
        last_end = max(lesson.period.end_utc for lesson in source_lessons)
        for lesson in by_assignment.get(target, []):
            if lesson.lesson_id in protected_ids:
                continue
            if lesson.period.start_utc < last_end:
                violations.append(
                    ValidationViolation(
                        ValidationViolationCode.PRECEDENCE_VIOLATION,
                        "A new lesson starts before its predecessor unit ended.",
                        assignment_id=target,
                        lesson_id=lesson.lesson_id,
                    )
                )


def _check_travel(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    violations: list[ValidationViolation],
) -> None:
    """Reject a short travel gap of a teacher or class, and two building switches of a teacher."""
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    by_teacher_day: dict[tuple[int, date], list[ScheduledLesson]] = defaultdict(list)
    for lesson in candidate.lessons:
        assignment = assignments.get(lesson.assignment_id)
        if assignment is None:
            continue
        by_teacher_day[(_teacher_for(lesson, assignment), lesson.period.school_date)].append(lesson)
    for (teacher_id, _school_date), lessons in sorted(
        by_teacher_day.items(), key=lambda item: (item[0][0], item[0][1])
    ):
        reason = day_travel_violation(snapshot, lessons)
        if reason is not None:
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.TRAVEL_VIOLATION,
                    reason,
                    resource_type="teacher",
                    resource_id=teacher_id,
                )
            )
    for (class_id, _school_date), lessons in sorted(_class_days(candidate, assignments).items()):
        placements = [(row.period, lesson_building(snapshot, row)) for row in lessons]
        if any(
            class_travel_forbids(snapshot, class_id, first, second)
            for first, second in combinations(placements, 2)
        ):
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.TRAVEL_VIOLATION,
                    "A class has less than the school travel minutes between buildings.",
                    resource_type="class",
                    resource_id=class_id,
                )
            )


def _check_role_capacity(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    assignments: Mapping[int, Assignment],
    violations: list[ValidationViolation],
) -> None:
    """Reject a teacher-week whose scheduled minutes exceed the role cap.

    Protected or already started lessons are facts: a week with no editable
    non-started lesson is never reported, so a lowered cap cannot invalidate a
    past/published candidate on its own.
    """
    if not any(not role.protected for role in snapshot.teacher_roles):
        return
    protected_ids = frozenset(lesson.lesson_id for lesson in snapshot.protected_lessons)
    minutes: dict[tuple[int, int, int], int] = defaultdict(int)
    checkable: set[tuple[int, int, int]] = set()
    for lesson in candidate.lessons:
        assignment = assignments.get(lesson.assignment_id)
        if assignment is None:
            continue
        teacher_id = _teacher_for(lesson, assignment)
        iso_year, iso_week = iso_week_of(lesson.period.school_date)
        key = (teacher_id, iso_year, iso_week)
        minutes[key] += lesson.period.duration_minutes
        if lesson.lesson_id not in protected_ids and not _has_started(snapshot, lesson):
            checkable.add(key)
    for (teacher_id, iso_year, iso_week), scheduled in sorted(minutes.items()):
        if (teacher_id, iso_year, iso_week) not in checkable:
            continue
        cap = snapshot.weekly_teaching_cap(teacher_id, iso_year, iso_week)
        if cap is None or scheduled <= cap:
            continue
        violations.append(
            ValidationViolation(
                ValidationViolationCode.ROLE_CAPACITY,
                (
                    f"A teacher has {scheduled} teaching minutes in ISO week "
                    f"{iso_year}-W{iso_week:02d}, above the role capacity of {cap}."
                ),
                resource_type="teacher",
                resource_id=teacher_id,
            )
        )


def _broken_teacher_limits(
    snapshot: PlanningSnapshot,
    lessons: Sequence[ScheduledLesson],
    assignments: Mapping[int, Assignment],
) -> list[tuple[ValidationViolationCode, TeacherWeekLimit, int]]:
    """``(code, limit, amount)`` of each teacher week above a maximum.

    The amount is in minutes or in days. Facts are never revalidated: a week is
    reported only when an editable lesson adds to what the facts already use.
    """
    weeks = TeacherWeeks.of(snapshot.school_rules)
    if weeks is None:
        return []
    facts = TeacherWeeks(weeks.limits)
    protected_ids = frozenset(lesson.lesson_id for lesson in snapshot.protected_lessons)
    editable = TeacherWeeks(weeks.limits)
    for lesson in lessons:
        assignment = assignments.get(lesson.assignment_id)
        if assignment is None:
            continue
        row = (
            _teacher_for(lesson, assignment),
            assignment.class_ids,
            lesson.period.school_date,
            lesson.period.duration_minutes,
        )
        weeks.add(*row)
        fact = lesson.lesson_id in protected_ids or _has_started(snapshot, lesson)
        (facts if fact else editable).add(*row)
    broken: list[tuple[ValidationViolationCode, TeacherWeekLimit, int]] = []
    for index, limit in enumerate(weeks.limits):
        minutes, days = weeks.minutes(index), len(weeks.days(index))
        if limit.max_minutes is not None and minutes > limit.max_minutes:
            if editable.minutes(index):
                broken.append((ValidationViolationCode.TEACHER_HOUR_LIMIT, limit, minutes))
        if limit.max_days is not None and days > limit.max_days:
            if days > len(facts.days(index)):
                broken.append((ValidationViolationCode.TEACHER_DAY_LIMIT, limit, days))
    return broken


def teacher_week_violations(
    snapshot: PlanningSnapshot, lessons: Sequence[ScheduledLesson]
) -> list[ValidationViolation]:
    """The teacher week maxima that ``lessons`` break (C09)."""
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    return [
        ValidationViolation(
            code,
            f"A teacher is above a school rule in the week of {limit.days[0].isoformat()}: "
            f"{limit.sentence or code.value}",
            resource_type="teacher",
            resource_id=limit.teacher_id,
        )
        for code, limit, _ in _broken_teacher_limits(snapshot, lessons, assignments)
    ]


def _class_hours(snapshot: PlanningSnapshot):
    return snapshot.school_rules.class_hours if snapshot.school_rules else None


def _has_lunch_turns(snapshot: PlanningSnapshot, class_id: int, day: date) -> bool:
    rules = _class_hours(snapshot)
    return bool(rules and rules.turns_for(snapshot.class_building_on(class_id, day)))


def class_day_shape(
    snapshot: PlanningSnapshot, class_id: int, day: date
) -> tuple[DayShape, tuple[Interval, ...]]:
    """The class hour rules of one class day and the grid hours of its building."""
    rules = _class_hours(snapshot)
    lunch = snapshot.lunch_rule
    building = snapshot.grid_building_for_class_on(class_id, day)
    shape = DayShape(
        turns=rules.turns_for(snapshot.class_building_on(class_id, day)) if rules else (),
        lunch=(lunch.window_start_minutes, lunch.window_end_minutes, lunch.minimum_minutes)
        if lunch
        else None,
        short_day=rules.short_day if rules else None,
        max_day=rules.max_day_minutes if rules else None,
        # A set: parallel groups of one class at one time are one hour for a student.
        group=tuple(
            sorted(
                {
                    local_interval(period)
                    for period in snapshot.school_rules.group_periods_on(class_id, day)
                }
            )
        )
        if snapshot.school_rules and snapshot.school_rules.group_lessons
        else (),
    )
    slots = tuple(
        slot.local_minutes
        for slot in snapshot.day_grid(day.weekday())
        if slot.building_id in (None, building)
    )
    return shape, slots


def _interval(lesson: ScheduledLesson) -> Interval:
    return (_local_minutes(lesson.period.start_local), _local_minutes(lesson.period.end_local))


def _any_editable(snapshot: PlanningSnapshot, lessons: Sequence[ScheduledLesson]) -> bool:
    """Facts are never revalidated: something must be neither protected nor started."""
    return any(
        not _has_started(snapshot, lesson)
        and all(
            row.lesson_id != lesson.lesson_id
            for row in snapshot.protected_on(lesson.period.school_date)
        )
        for lesson in lessons
    )


def _class_violation(
    code: ValidationViolationCode, class_id: int, message: str
) -> ValidationViolation:
    return ValidationViolation(code, message, resource_type="class", resource_id=class_id)


def local_interval(period) -> Interval:
    return (_local_minutes(period.start_local), _local_minutes(period.end_local))


def block_day(
    snapshot: PlanningSnapshot, assignment, day: date
) -> tuple[BlockLimits, tuple[Interval, ...], tuple[DayShape, ...]] | None:
    """The block limits of an assignment day, with its grid hours and class lunches."""
    rules = snapshot.school_rules.block_rules if snapshot.school_rules else None
    limits = rules.limits_on(assignment.assignment_id, day) if rules else None
    if limits is None:
        return None
    days = [class_day_shape(snapshot, class_id, day) for class_id in assignment.class_ids]
    slots = tuple(sorted({slot for _shape, rows in days for slot in rows}))
    return limits, slots, tuple(dict.fromkeys(shape for shape, _rows in days))


def concentration_chains(snapshot: PlanningSnapshot) -> tuple[tuple[int, ...], ...]:
    """Concentrated assignments of one teacher and subject, in the order they are taught.

    Started means taught: a protected lesson still ahead does not count, so the order
    does not move with the clock. Already started first, then the fewest remaining minutes, then the id (F4-R25).
    """
    rules = snapshot.school_rules.block_rules if snapshot.school_rules else None
    concentrated = rules.concentrated() if rules else frozenset()
    if not concentrated:
        return ()
    begun = {row.assignment_id for row in snapshot.protected_lessons if _has_started(snapshot, row)}
    groups: dict[tuple[int, int], list] = defaultdict(list)
    for assignment in snapshot.assignments:
        identity = assignment.assignment_id
        if identity not in concentrated:
            continue
        started = identity in begun or sum(snapshot.executed_for(identity).values()) > 0
        remaining = residual_minutes(snapshot, identity) + protected_credit_minutes(
            snapshot, identity
        )
        groups[(assignment.teacher_id, assignment.subject_id)].append(
            (not started, remaining, identity)
        )
    return tuple(
        tuple(row[2] for row in sorted(rows))
        for _key, rows in sorted(groups.items())
        if len(rows) > 1
    )


def concentration_pairs(snapshot: PlanningSnapshot) -> tuple[tuple[int, int], ...]:
    """Every (earlier, later) pair, for the models that order like a precedence."""
    return tuple(
        pair for chain in concentration_chains(snapshot) for pair in combinations(chain, 2)
    )


def _is_fact(snapshot: PlanningSnapshot, lesson: ScheduledLesson) -> bool:
    return not _any_editable(snapshot, (lesson,))


def block_violations(
    snapshot: PlanningSnapshot, lessons: Sequence[ScheduledLesson]
) -> list[ValidationViolation]:
    """Block limits by assignment day, and the concentration order (F4-I03)."""
    if not snapshot.school_rules or snapshot.school_rules.block_rules is None:
        return []
    by_day: dict[tuple[int, date], list[ScheduledLesson]] = defaultdict(list)
    by_assignment: dict[int, list[ScheduledLesson]] = defaultdict(list)
    for lesson in lessons:
        by_day[(lesson.assignment_id, lesson.period.school_date)].append(lesson)
        by_assignment[lesson.assignment_id].append(lesson)
    found = []
    for (identity, day), rows in sorted(by_day.items()):
        assignment = snapshot.assignment_for(identity)
        context = block_day(snapshot, assignment, day) if assignment else None
        if context is None:
            continue
        limits, slots, shapes = context
        editable = frozenset(_interval(row) for row in rows if not _is_fact(snapshot, row))
        for name in block_breaches(
            [
                *snapshot.school_rules.block_rules.given_on(identity, day),
                *(_interval(row) for row in rows),
            ],
            limits,
            slots,
            shapes,
            editable,
        ):
            found.append(
                ValidationViolation(
                    ValidationViolationCode.BLOCK_SHAPE,
                    f"Assignment {identity} breaks {name} on {day.isoformat()}.",
                    assignment_id=identity,
                )
            )
    for chain in concentration_chains(snapshot):
        end = None
        for identity in chain:
            rows = by_assignment.get(identity, ())
            if end is not None and any(
                row.period.start_utc < end and not _is_fact(snapshot, row) for row in rows
            ):
                found.append(
                    ValidationViolation(
                        ValidationViolationCode.CONCENTRATION_ORDER,
                        f"Assignment {identity} starts before the previous concentrated one ends.",
                        assignment_id=identity,
                    )
                )
            for row in rows:
                if end is None or row.period.end_utc > end:
                    end = row.period.end_utc
    return found


def simultaneous_limit_violations(
    snapshot: PlanningSnapshot, lessons: Sequence[ScheduledLesson]
) -> list[ValidationViolation]:
    """The simultaneous limits that ``lessons`` break through an editable lesson (C09).

    Facts count in the concurrency, but a peak made only of facts is never reported.
    """
    rules = snapshot.school_rules
    if rules is None or not rules.simultaneous_limits:
        return []
    protected_ids = frozenset(lesson.lesson_id for lesson in snapshot.protected_lessons)
    found: list[ValidationViolation] = []
    for limit in rules.simultaneous_limits:
        members = set(limit.assignment_ids)
        days: dict[date, list[ScheduledLesson]] = defaultdict(list)
        for lesson in lessons:
            if lesson.assignment_id in members and lesson.period.school_date in limit.days:
                days[lesson.period.school_date].append(lesson)
        for day, rows in sorted(days.items()):
            events: dict[datetime, list[int]] = defaultdict(lambda: [0, 0])
            for lesson in rows:
                fact = lesson.lesson_id in protected_ids or _has_started(snapshot, lesson)
                column = 1 if fact else 0
                events[lesson.period.start_utc][column] += 1
                events[lesson.period.end_utc][column] -= 1
            for period in given_on(limit, day):
                events[period.start_utc][1] += 1
                events[period.end_utc][1] -= 1
            editable = facts = 0
            for moment in sorted(events):
                editable_delta, fact_delta = events[moment]
                editable += editable_delta
                facts += fact_delta
                if editable > 0 and editable + facts > limit.maximum:
                    detail = f" {limit.sentence}" if limit.sentence else ""
                    found.append(
                        ValidationViolation(
                            ValidationViolationCode.SIMULTANEOUS_LIMIT,
                            f"A school rule allows at most {limit.maximum} simultaneous lessons "
                            f"on {day.isoformat()}.{detail}",
                        )
                    )
                    break
    return found


def day_violations(
    snapshot: PlanningSnapshot, class_id: int, day: date, lessons: Sequence[ScheduledLesson]
) -> list[ValidationViolation]:
    """The daily cap, lunch turns and short day of the ``lessons`` of one class day (C09).

    A short day is reported as it stands: ``validate_candidate`` drops the ones
    that ``accepted_short_days`` proves unavoidable.
    """
    if not _class_hours(snapshot) or not _any_editable(snapshot, lessons):
        return []
    shape, slots = class_day_shape(snapshot, class_id, day)
    intervals = [_interval(lesson) for lesson in lessons]
    found = []
    minutes = sum(lesson.period.duration_minutes for lesson in lessons)
    if shape.max_day is not None and minutes > shape.max_day:
        found.append(
            _class_violation(
                ValidationViolationCode.CLASS_HOUR_LIMIT,
                class_id,
                f"A class has {minutes} minutes on {day.isoformat()}, above {shape.max_day}.",
            )
        )
    for reason in day_reasons(intervals, slots, shape):
        found.append(
            _class_violation(
                ValidationViolationCode(reason.value),
                class_id,
                f"A class day breaks {reason.value} on {day.isoformat()}.",
            )
        )
    return found


def week_violations(
    snapshot: PlanningSnapshot, class_id: int, lessons: Sequence[ScheduledLesson]
) -> list[ValidationViolation]:
    """The weekly cap of the ``lessons`` of one class in one ISO week (C09).

    The weekly cap of a teacher is ``ROLE_CAPACITY``.
    """
    rules = _class_hours(snapshot)
    if not rules or rules.max_week_minutes is None:
        return []
    minutes = sum(lesson.period.duration_minutes for lesson in lessons)
    if lessons:
        week = iso_week_of(lessons[0].period.school_date)
        minutes += rules.given_minutes().get((class_id, week), 0)
    if minutes <= rules.max_week_minutes or not _any_editable(snapshot, lessons):
        return []
    return [
        _class_violation(
            ValidationViolationCode.CLASS_HOUR_LIMIT,
            class_id,
            f"A class has {minutes} minutes in one week, above {rules.max_week_minutes}.",
        )
    ]


def _class_days(
    candidate: CandidateSchedule, assignments: Mapping[int, Assignment]
) -> dict[tuple[int, date], list[ScheduledLesson]]:
    """A joint lesson counts once for each of its classes."""
    days: dict[tuple[int, date], list[ScheduledLesson]] = defaultdict(list)
    for lesson in candidate.lessons:
        assignment = assignments.get(lesson.assignment_id)
        if assignment is None:
            continue
        for class_id in assignment.class_ids:
            days[(class_id, lesson.period.school_date)].append(lesson)
    return days


def _day_can_comply(
    snapshot: PlanningSnapshot, class_id: int, units: Sequence[Assignment], day: date
) -> bool:
    """True when the hours the class can still use on ``day`` make a compliant day."""
    if day.weekday() not in snapshot.grid_weekdays or snapshot.blocked_on(class_id, day):
        return False
    if day in snapshot.protected_dates:
        return False
    shape, slots = class_day_shape(snapshot, class_id, day)
    possible = usable_class_hours(snapshot, class_id, units, day, slots)
    return compliant_day_possible(possible, slots, shape)


def usable_class_hours(
    snapshot: PlanningSnapshot,
    class_id: int,
    units: Sequence[Assignment],
    day: date,
    slots: Sequence[Interval],
) -> list[Interval]:
    """The grid hours of ``day`` in which the class can still have a lesson."""
    building = snapshot.grid_building_for_class_on(class_id, day)
    closed = snapshot.hard_unavailable_on(UnavailableResource.CLASS, class_id, day)
    possible = []
    for start, end in slots:
        period = normalize_period(
            day,
            time(start // 60, start % 60),
            time(end // 60, end % 60),
            snapshot.timezone_name,
            building_id=building,
        )
        if snapshot.now_utc is not None and period.start_utc <= snapshot.now_utc:
            continue
        if any(row.overlaps(period) for row in closed):
            continue
        if snapshot.school_rules and all(
            snapshot.school_rules.blocks(unit.assignment_id, period) for unit in units
        ):
            continue
        possible.append((start, end))
    return possible


def last_compliant_day(snapshot: PlanningSnapshot, class_id: int) -> date:
    """The last day on which the class can still have a compliant day."""
    units = [row for row in snapshot.assignments if class_id in row.class_ids]
    current = max(snapshot.assignment_end_date(unit) for unit in units)
    while current >= snapshot.origin and not _day_can_comply(snapshot, class_id, units, current):
        current -= timedelta(days=1)
    return current


def _short_day_exceptions(
    snapshot: PlanningSnapshot,
    days: Mapping[tuple[int, date], Sequence[ScheduledLesson]],
    short: Sequence[tuple[int, date]],
) -> set[tuple[int, date]]:
    """The short days that the candidate itself proves unavoidable (W10)."""
    accepted = set()
    last_possible: dict[int, date] = {}
    minutes_by_class: dict[int, list[tuple[date, int]]] = {}
    single = _class_hours(snapshot).short_day.single
    booked = booked_intervals(
        {lesson.lesson_id: lesson for rows in days.values() for lesson in rows}.values()
    )
    for class_id, day in short:
        lessons = days[(class_id, day)]
        # A lesson that cannot move, or that a rule asked for at this time (W10 (c)).
        if any(
            not _any_editable(snapshot, (lesson,))
            or is_pinned(snapshot, booked, lesson.assignment_id, lesson.period)
            for lesson in lessons
        ):
            accepted.add((class_id, day))
            continue
        if class_id not in minutes_by_class:
            minutes_by_class[class_id] = [
                (other_day, sum(lesson.period.duration_minutes for lesson in rows))
                for (other_class, other_day), rows in days.items()
                if other_class == class_id
            ]
        remaining = sum(
            minutes for other_day, minutes in minutes_by_class[class_id] if other_day >= day
        )
        if remaining < single:
            accepted.add((class_id, day))
            continue
        if class_id not in last_possible:
            last_possible[class_id] = last_compliant_day(snapshot, class_id)
        if day > last_possible[class_id]:
            accepted.add((class_id, day))
    return accepted


def _class_hour_report(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    assignments: Mapping[int, Assignment],
) -> tuple[list[ValidationViolation], list[tuple[int, date, int]]]:
    """Violations of every class day and week, and the accepted short days."""
    if not _class_hours(snapshot):
        return [], []
    days = _class_days(candidate, assignments)
    weeks: dict[tuple[int, tuple[int, int]], list[ScheduledLesson]] = defaultdict(list)
    for (class_id, day), lessons in days.items():
        weeks[(class_id, iso_week_of(day))].extend(lessons)
    by_day = {
        key: day_violations(snapshot, key[0], key[1], lessons)
        for key, lessons in sorted(days.items())
    }
    short = [
        key
        for key, found in by_day.items()
        if any(row.code is ValidationViolationCode.SHORT_DAY for row in found)
    ]
    accepted = _short_day_exceptions(snapshot, days, short) if short else set()
    violations = [
        row
        for key, found in by_day.items()
        for row in found
        if not (key in accepted and row.code is ValidationViolationCode.SHORT_DAY)
    ]
    for (class_id, _week), lessons in sorted(weeks.items()):
        violations.extend(week_violations(snapshot, class_id, lessons))
    exceptions = [
        (class_id, day, sum(row.period.duration_minutes for row in days[(class_id, day)]))
        for class_id, day in sorted(accepted)
    ]
    return violations, exceptions


def missing_hours_fill_day(
    snapshot: PlanningSnapshot,
    class_id: int,
    lessons: Sequence[ScheduledLesson],
    free: Sequence[Period],
    missing_minutes: int,
) -> bool:
    """True when the class's missing hours can turn the day into one that is not short."""
    day = free[0].school_date
    shape, slots = class_day_shape(snapshot, class_id, day)
    given = [_interval(lesson) for lesson in lessons]
    hours = [(_local_minutes(row.start_local), _local_minutes(row.end_local)) for row in free]
    return any(
        sum(end - start for start, end in extra) <= missing_minutes
        and day_complies([*given, *extra], slots, shape)
        for size in range(1, len(hours) + 1)
        for extra in combinations(hours, size)
    )


def accepted_short_days(
    snapshot: PlanningSnapshot, candidate: CandidateSchedule
) -> list[tuple[int, date, int]]:
    """``(class_id, date, minutes)`` of the short days the validator accepts (W12)."""
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    return _class_hour_report(snapshot, candidate, assignments)[1]


def day_rule_breaches(
    snapshot: PlanningSnapshot, lessons: Sequence[ScheduledLesson], day: date
) -> Counter[tuple[ValidationViolationCode, str | None, int | None]]:
    """How much the lunch, presence, travel and cap rules are broken around one date.

    Lunch, presence and travel count breaches; a day or week above a cap counts
    its minutes, so subtracting two results shows what got worse. A short day is
    not counted: moving a lesson out of a day may shorten it.
    """
    week = iso_week_of(day)
    on_day = CandidateSchedule(tuple(row for row in lessons if row.period.school_date == day))
    in_week = CandidateSchedule(
        tuple(row for row in lessons if iso_week_of(row.period.school_date) == week)
    )
    violations: list[ValidationViolation] = []
    _check_lunch(snapshot, on_day, violations)
    _check_teacher_presence(snapshot, on_day, frozenset(), violations)
    _check_travel(snapshot, on_day, violations)
    violations.extend(simultaneous_limit_violations(snapshot, on_day.lessons))
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    _check_role_capacity(snapshot, in_week, assignments, violations)
    breaches = Counter((row.code, row.resource_type, row.resource_id) for row in violations)
    for code, limit, amount in _broken_teacher_limits(snapshot, in_week.lessons, assignments):
        breaches[(code, "teacher", limit.teacher_id)] += amount
    for row in block_violations(snapshot, in_week.lessons):
        breaches[(row.code, "assignment", row.assignment_id)] += 1
    for (class_id, lesson_day), rows in _class_days(on_day, assignments).items():
        for row in day_violations(snapshot, class_id, lesson_day, rows):
            minutes = sum(lesson.period.duration_minutes for lesson in rows)
            if row.code is ValidationViolationCode.CLASS_HOUR_LIMIT:
                breaches[(row.code, "class", class_id)] += minutes
            elif row.code is ValidationViolationCode.CLASS_LUNCH:
                breaches[(row.code, "class", class_id)] += 1
    class_weeks: dict[int, list[ScheduledLesson]] = defaultdict(list)
    for (class_id, _), rows in _class_days(in_week, assignments).items():
        class_weeks[class_id].extend(rows)
    for class_id, rows in class_weeks.items():
        for row in week_violations(snapshot, class_id, rows):
            breaches[(row.code, "class", class_id)] += sum(
                lesson.period.duration_minutes for lesson in rows
            )
    for key in breaches:
        code, _, teacher_id = key
        if code is ValidationViolationCode.ROLE_CAPACITY:
            breaches[key] = sum(
                row.period.duration_minutes
                for row in in_week.lessons
                if _teacher_for(row, assignments[row.assignment_id]) == teacher_id
            )
    return breaches


def validate_candidate(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
) -> ValidationReport:
    """Recompute every invariant from the snapshot and the materialized lessons."""
    if type(snapshot) is not PlanningSnapshot or type(candidate) is not CandidateSchedule:
        raise ValueError("Validation needs a snapshot and a candidate schedule.")
    violations: list[ValidationViolation] = []
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    protected_ids = frozenset(lesson.lesson_id for lesson in snapshot.protected_lessons)

    lesson_by_id: dict[int, ScheduledLesson] = {}
    source_ids: set[int] = set()
    for lesson in candidate.lessons:
        if lesson.lesson_id in lesson_by_id:
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.DUPLICATE_IDENTITY,
                    "Lesson identities must be unique inside a candidate.",
                    lesson_id=lesson.lesson_id,
                )
            )
            continue
        lesson_by_id[lesson.lesson_id] = lesson
        if lesson.source_lesson_id is not None:
            if lesson.source_lesson_id in source_ids:
                violations.append(
                    ValidationViolation(
                        ValidationViolationCode.DUPLICATE_IDENTITY,
                        "Two lessons claim the same published identity.",
                        lesson_id=lesson.lesson_id,
                    )
                )
            source_ids.add(lesson.source_lesson_id)

    accountable: dict[int, list[ScheduledLesson]] = defaultdict(list)
    for lesson in candidate.lessons:
        assignment = assignments.get(lesson.assignment_id)
        if assignment is None:
            violations.extend(lesson_violations(snapshot, lesson, assignments=assignments))
            continue
        accountable[assignment.assignment_id].append(lesson)
        violations.extend(
            lesson_violations(
                snapshot, lesson, assignments=assignments, protected_ids=protected_ids
            )
        )

    unplaced_by_assignment: dict[int, list[UnplacedModule]] = defaultdict(list)
    for entry in candidate.unplaced:
        if entry.assignment_id not in assignments:
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.UNKNOWN_ASSIGNMENT,
                    "An unplaced module references an assignment outside the snapshot.",
                    assignment_id=entry.assignment_id,
                )
            )
            continue
        unplaced_by_assignment[entry.assignment_id].append(entry)

    for assignment in snapshot.assignments:
        lessons = accountable.get(assignment.assignment_id, [])
        unplaced_entries = unplaced_by_assignment.get(assignment.assignment_id, ())
        _check_curriculum(snapshot, assignment, lessons, violations, unplaced=unplaced_entries)
        _check_partial_credit(
            lessons, protected_ids, violations, has_unplaced=bool(unplaced_entries)
        )
        residual = sum(
            module.required_minutes
            - snapshot.executed_for(assignment.assignment_id).get(module.module_id, 0)
            for module in assignment.modules
        )
        credited = sum(lesson.credit_minutes for lesson in lessons)
        unplaced_total = sum(entry.minutes for entry in unplaced_entries)
        if credited + unplaced_total != residual:
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.COVERAGE_MISMATCH,
                    "Candidate credit plus unplaced minutes does not equal residual demand.",
                    assignment_id=assignment.assignment_id,
                )
            )

    resource_intervals: dict[tuple[str, int, date], list] = defaultdict(list)
    for assignment_id, lessons in accountable.items():
        assignment = assignments[assignment_id]
        for lesson in lessons:
            for class_id in assignment.class_ids:
                resource_intervals[("class", class_id, lesson.period.school_date)].append(
                    (lesson.period.start_utc, lesson.period.end_utc)
                )
            exclusive = [("teacher", _teacher_for(lesson, assignment))]
            if lesson.room_id not in snapshot.shared_room_ids:
                exclusive.append(("room", lesson.room_id))
            for kind, resource_id in exclusive:
                resource_intervals[(kind, resource_id, lesson.period.school_date)].append(
                    (lesson.period.start_utc, lesson.period.end_utc)
                )
    for (kind, resource_id, _), rows in sorted(
        resource_intervals.items(), key=lambda item: str(item[0])
    ):
        previous_end = None
        for start, end in sorted(rows):
            if previous_end is not None and start < previous_end:
                violations.append(
                    ValidationViolation(
                        ValidationViolationCode.RESOURCE_CONFLICT,
                        "Two lessons overlap for the same resource.",
                        resource_type=kind,
                        resource_id=resource_id,
                    )
                )
            previous_end = end if previous_end is None else max(previous_end, end)

    protected_by_id = {lesson.lesson_id: lesson for lesson in snapshot.protected_lessons}
    for lesson_id, protected in sorted(protected_by_id.items()):
        found = lesson_by_id.get(lesson_id)
        if found is None or _physical_key(found) != _physical_key(protected):
            violations.append(
                ValidationViolation(
                    ValidationViolationCode.PROTECTED_LESSON_CHANGED,
                    "A protected published lesson changed its physical identity.",
                    lesson_id=lesson_id,
                )
            )

    _check_reservations(snapshot, lesson_by_id, violations)
    _check_precedences(snapshot, candidate, protected_ids, violations)
    _check_lunch(snapshot, candidate, violations)
    _check_teacher_presence(snapshot, candidate, protected_ids, violations)
    _check_travel(snapshot, candidate, violations)
    _check_role_capacity(snapshot, candidate, assignments, violations)
    violations.extend(teacher_week_violations(snapshot, candidate.lessons))
    violations.extend(block_violations(snapshot, candidate.lessons))
    violations.extend(simultaneous_limit_violations(snapshot, candidate.lessons))
    violations.extend(_class_hour_report(snapshot, candidate, assignments)[0])

    credited_minutes = {
        assignment.assignment_id: sum(
            lesson.credit_minutes for lesson in accountable.get(assignment.assignment_id, [])
        )
        for assignment in snapshot.assignments
    }
    incomplete = set(incomplete_class_ids(snapshot, candidate))
    completion_dates: dict[int, date] = {}
    for assignment_id, lessons in accountable.items():
        for class_id in assignments[assignment_id].class_ids:
            if class_id in incomplete:
                continue
            for lesson in lessons:
                previous = completion_dates.get(class_id)
                if previous is None or lesson.period.school_date > previous:
                    completion_dates[class_id] = lesson.period.school_date
    return ValidationReport(
        validator_version=VALIDATOR_VERSION,
        violations=tuple(violations),
        credited_minutes=credited_minutes,
        completion_dates=completion_dates,
        total_credit_minutes=sum(credited_minutes.values()),
    )
