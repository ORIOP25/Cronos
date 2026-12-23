"""Honest diagnoses: minimum deficits only when demonstrated, estimates labelled.

The aggregate precheck proves a lower bound of missing minutes for one
assignment intersection (class, teacher, room, calendar). That quantity is
reported as proven; anything softer is an estimate or unknown. A search
interruption never becomes an impossibility claim.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from enum import StrEnum
from functools import cache

from app.scheduler.domain.block_gate import BlockGate
from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    PlanningSnapshot,
    ScheduledLesson,
    incomplete_class_ids,
)
from app.scheduler.domain.candidate_validation import (
    ValidationViolationCode,
    day_violations,
    lesson_violations,
    missing_hours_fill_day,
    week_violations,
)
from app.scheduler.domain.capacity import (
    CapacityCheck,
    aggregate_capacity_check,
    available_rooms,
    eligible_periods,
    residual_minutes,
)
from app.scheduler.domain.role_capacity import iso_week_of
from app.scheduler.domain.rule_primitives import RoomChoice
from app.scheduler.domain.subject_gate import SubjectGate
from app.scheduler.domain.teacher_limits import TeacherWeeks
from app.scheduler.domain.teacher_presence import impossible_presence_teacher_ids
from app.scheduler.domain.travel import (
    lesson_building,
    option_building,
    teacher_day_lunch_complies,
    travel_violation_for_placements,
)


class DiagnosisCode(StrEnum):
    INSUFFICIENT_INTERSECTION = "INSUFFICIENT_INTERSECTION"
    INSUFFICIENT_CLASS_TIME = "INSUFFICIENT_CLASS_TIME"
    INSUFFICIENT_TEACHER_TIME = "INSUFFICIENT_TEACHER_TIME"
    INFEASIBLE_PROVEN = "INFEASIBLE_PROVEN"
    SEARCH_INCONCLUSIVE = "SEARCH_INCONCLUSIVE"
    BASELINE_STALE = "BASELINE_STALE"
    EXCESS_EXECUTED_CREDIT = "EXCESS_EXECUTED_CREDIT"
    EXECUTION_FAILURE = "EXECUTION_FAILURE"
    JOINT_NO_COMMON_TIME = "JOINT_NO_COMMON_TIME"
    PROTECTED_AVAILABILITY_CONFLICT = "PROTECTED_AVAILABILITY_CONFLICT"
    TEACHER_PRESENCE_RULES = "TEACHER_PRESENCE_RULES"
    TEACHER_PRESENCE_IMPOSSIBLE = "TEACHER_PRESENCE_IMPOSSIBLE"
    MODULE_WITHOUT_ACTIVE_TEACHER = "MODULE_WITHOUT_ACTIVE_TEACHER"
    TRAVEL_BETWEEN_BUILDINGS = "TRAVEL_BETWEEN_BUILDINGS"
    CLASS_HOUR_LIMIT = "CLASS_HOUR_LIMIT"
    SHORT_DAY = "SHORT_DAY"
    CLASS_LUNCH = "CLASS_LUNCH"
    BLOCK_SHAPE = "BLOCK_SHAPE"
    SCHOOL_RULE = "SCHOOL_RULE"
    ROOM_RULE = "ROOM_RULE"
    ROOM_TOO_SMALL = "ROOM_TOO_SMALL"


class EvidenceKind(StrEnum):
    PROVEN_LOWER_BOUND = "PROVEN_LOWER_BOUND"
    PROVEN_SCOPE = "PROVEN_SCOPE"
    ESTIMATE = "ESTIMATE"
    UNKNOWN = "UNKNOWN"


_CLASS_RULE_MESSAGES = {
    DiagnosisCode.CLASS_HOUR_LIMIT: "The class hour limit prevented placing remaining demand.",
    DiagnosisCode.SHORT_DAY: "The minimum hours of a class day prevented placing remaining demand.",
    DiagnosisCode.CLASS_LUNCH: "The class lunch turns prevented placing remaining demand.",
}
_TRIAL_LESSON = 2**62

REVIEW_AVAILABILITY = "REVIEW_AVAILABILITY"
REVIEW_END_DATE = "REVIEW_END_DATE"
REVIEW_RECORDED_PROGRESS = "REVIEW_RECORDED_PROGRESS"
REVIEW_ROOMS = "REVIEW_ROOMS"
REVIEW_SAFETY_LIMIT = "REVIEW_SAFETY_LIMIT"
REVIEW_STABILITY_WINDOW = "REVIEW_STABILITY_WINDOW"


@dataclass(frozen=True)
class Diagnosis:
    code: DiagnosisCode
    evidence_kind: EvidenceKind
    message: str
    scope: str
    minimum_missing_minutes: int | None = None
    affected_class_ids: tuple[int, ...] = ()
    affected_subject_id: int | None = None
    affected_teacher_ids: tuple[int, ...] = ()
    suggestions: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.message or not self.scope:
            raise ValueError("A diagnosis needs a message and a scope.")
        if self.minimum_missing_minutes is not None:
            if self.evidence_kind is not EvidenceKind.PROVEN_LOWER_BOUND:
                raise ValueError("Only a proven lower bound carries a minimum deficit.")
            if type(self.minimum_missing_minutes) is not int or self.minimum_missing_minutes <= 0:
                raise ValueError("A minimum deficit must be positive minutes.")


def diagnose_protected_availability(snapshot: PlanningSnapshot) -> tuple[Diagnosis, ...]:
    """Hard availability cannot invalidate a position that recovery must preserve."""
    protected_ids = frozenset(row.lesson_id for row in snapshot.protected_lessons)
    diagnoses = []
    for lesson in snapshot.protected_lessons:
        if not any(
            row.code is ValidationViolationCode.RESOURCE_UNAVAILABLE
            for row in lesson_violations(snapshot, lesson, protected_ids=protected_ids)
        ):
            continue
        assignment = snapshot.assignment_for(lesson.assignment_id)
        diagnoses.append(
            Diagnosis(
                code=DiagnosisCode.PROTECTED_AVAILABILITY_CONFLICT,
                evidence_kind=EvidenceKind.PROVEN_SCOPE,
                message=(
                    f"A protected lesson on {lesson.period.school_date} at "
                    f"{lesson.period.start_local} overlaps hard resource unavailability."
                ),
                scope=f"PROTECTED_LESSON:{lesson.lesson_id}",
                affected_class_ids=assignment.class_ids,
                affected_subject_id=assignment.subject_id,
                suggestions=(REVIEW_AVAILABILITY, REVIEW_STABILITY_WINDOW),
            )
        )
    return tuple(diagnoses)


def diagnose_capacity(
    snapshot: PlanningSnapshot,
    check: CapacityCheck | tuple[Period, ...],
    periods: tuple[Period, ...] | None = None,
) -> tuple[Diagnosis, ...]:
    """Proven lower bounds of missing minutes for demand that cannot fit.

    The caller may pass the capacity check it already computed (so the eligible
    periods are never calculated twice) or the periods, in which case the check
    is computed here. When the only unit left with no eligible period is a single
    joint unit, its isolation is the proven cause and is reported as
    ``JOINT_NO_COMMON_TIME`` (WBS 3.9); every other proven deficit keeps its
    generic diagnosis, so a general infeasibility is never relabelled.
    """
    if isinstance(check, CapacityCheck):
        capacity = check
    else:
        periods = tuple(check)
        capacity = aggregate_capacity_check(snapshot, periods)
    classes = {row.assignment_id: tuple(row.class_ids) for row in snapshot.assignments}
    subjects = {row.assignment_id: row.subject_id for row in snapshot.assignments}
    isolated = _isolated_joint_unit(snapshot, periods) if periods is not None else None
    diagnoses: list[Diagnosis] = []
    if isolated is not None:
        diagnoses.append(joint_diagnosis(isolated))
    for assignment_id, deficit in sorted(capacity.deficits.items()):
        if deficit <= 0 or (isolated is not None and assignment_id == isolated.assignment_id):
            continue
        subject_id = subjects[assignment_id]
        diagnoses.append(
            Diagnosis(
                code=DiagnosisCode.INSUFFICIENT_INTERSECTION,
                evidence_kind=EvidenceKind.PROVEN_LOWER_BOUND,
                message=(
                    f"At least {deficit} minute(s) of demand have no eligible period "
                    "given class, teacher, room, calendar and date limits."
                ),
                scope=f"ASSIGNMENT:{assignment_id}",
                minimum_missing_minutes=deficit,
                affected_class_ids=classes[assignment_id],
                affected_subject_id=subject_id,
                suggestions=(REVIEW_AVAILABILITY, REVIEW_ROOMS, REVIEW_END_DATE),
            )
        )
    for class_id, deficit in sorted(capacity.class_deficits.items()):
        if deficit <= 0:
            continue
        diagnoses.append(
            Diagnosis(
                code=DiagnosisCode.INSUFFICIENT_CLASS_TIME,
                evidence_kind=EvidenceKind.PROVEN_LOWER_BOUND,
                message=(
                    f"At least {deficit} minute(s) of class demand have no eligible "
                    "period: a class attends one lesson at a time."
                ),
                scope=f"CLASS:{class_id}",
                minimum_missing_minutes=deficit,
                affected_class_ids=(class_id,),
                suggestions=(REVIEW_AVAILABILITY, REVIEW_ROOMS, REVIEW_END_DATE),
            )
        )
    for teacher_id, deficit in sorted(capacity.teacher_deficits.items()):
        if deficit <= 0:
            continue
        diagnoses.append(
            Diagnosis(
                code=DiagnosisCode.INSUFFICIENT_TEACHER_TIME,
                evidence_kind=EvidenceKind.PROVEN_LOWER_BOUND,
                message=(
                    f"At least {deficit} minute(s) of teacher demand have no eligible "
                    "period: a teacher gives one lesson at a time."
                ),
                scope=f"TEACHER:{teacher_id}",
                minimum_missing_minutes=deficit,
                affected_teacher_ids=(teacher_id,),
                suggestions=(REVIEW_AVAILABILITY, REVIEW_END_DATE),
            )
        )
    return tuple(diagnoses)


def _isolated_joint_unit(
    snapshot: PlanningSnapshot, periods: tuple[Period, ...]
) -> Assignment | None:
    """The single joint unit left without any eligible period, if it is alone."""
    blocked = [
        assignment
        for assignment in snapshot.assignments
        if not snapshot.teacher_is_inactive(assignment.teacher_id)
        and residual_minutes(snapshot, assignment.assignment_id) > 0
        and not eligible_periods(snapshot, assignment, periods)
    ]
    if len(blocked) == 1 and len(blocked[0].class_ids) > 1:
        return blocked[0]
    return None


def joint_diagnosis(unit: Assignment) -> Diagnosis:
    """``JOINT_NO_COMMON_TIME`` for an isolated joint unit, with its classes.

    The snapshot carries no names, so the message uses ids and the structured
    ``affected_class_ids``, ``affected_subject_id`` and ``scope`` carry the unit
    context (WBS 3.9).
    """
    return replace(
        diagnose_joint_no_common_time(
            str(unit.subject_id), tuple(str(class_id) for class_id in unit.class_ids)
        ),
        affected_class_ids=tuple(unit.class_ids),
        affected_subject_id=unit.subject_id,
        scope=f"JOINT_UNIT:{unit.subject_id}",
    )


def diagnose_joint_isolation(
    snapshot: PlanningSnapshot, periods: tuple[Period, ...]
) -> Diagnosis | None:
    """The joint isolation diagnosis when one joint unit alone has no period."""
    unit = _isolated_joint_unit(snapshot, periods)
    return None if unit is None else joint_diagnosis(unit)


def diagnose_joint_no_common_time(discipline: str, class_names: Sequence[str]) -> Diagnosis:
    """A joint unit with no shared free period, proven by isolation (WBS 3.9)."""
    joined = ", ".join(class_names)
    return Diagnosis(
        code=DiagnosisCode.JOINT_NO_COMMON_TIME,
        evidence_kind=EvidenceKind.PROVEN_SCOPE,
        message=f"As turmas {joined} não têm horas livres em comum para {discipline}.",
        scope="JOINT_UNIT",
        suggestions=(REVIEW_AVAILABILITY, REVIEW_END_DATE),
    )


def diagnose_scope_proof(message: str) -> Diagnosis:
    """A proof that covers the authorized scope without a per-resource minimum."""
    return Diagnosis(
        code=DiagnosisCode.INFEASIBLE_PROVEN,
        evidence_kind=EvidenceKind.PROVEN_SCOPE,
        message=message,
        scope="GLOBAL",
        suggestions=(REVIEW_AVAILABILITY, REVIEW_ROOMS, REVIEW_END_DATE),
    )


def diagnose_baseline_stale(missing_minutes: int, excess_minutes: int) -> Diagnosis:
    return Diagnosis(
        code=DiagnosisCode.BASELINE_STALE,
        evidence_kind=EvidenceKind.PROVEN_SCOPE,
        message=(
            "The published baseline no longer matches the current data "
            f"({missing_minutes} missing and {excess_minutes} excess published minute(s)); "
            "the repair was computed from the current state."
        ),
        scope="GLOBAL",
        suggestions=(REVIEW_RECORDED_PROGRESS, REVIEW_AVAILABILITY),
    )


def diagnose_inconclusive(message: str) -> Diagnosis:
    return Diagnosis(
        code=DiagnosisCode.SEARCH_INCONCLUSIVE,
        evidence_kind=EvidenceKind.UNKNOWN,
        message=(
            f"{message} The search did not prove that a complete schedule is impossible."
        ).strip(),
        scope="GLOBAL",
        suggestions=(REVIEW_SAFETY_LIMIT,),
    )


def diagnose_invalid_input(message: str) -> Diagnosis:
    return Diagnosis(
        code=DiagnosisCode.EXCESS_EXECUTED_CREDIT,
        evidence_kind=EvidenceKind.UNKNOWN,
        message=message,
        scope="GLOBAL",
        suggestions=(REVIEW_RECORDED_PROGRESS,),
    )


def diagnose_failure(message: str) -> Diagnosis:
    return Diagnosis(
        code=DiagnosisCode.EXECUTION_FAILURE,
        evidence_kind=EvidenceKind.UNKNOWN,
        message=message,
        scope="GLOBAL",
        suggestions=(REVIEW_SAFETY_LIMIT,),
    )


def diagnose_impossible_teacher_presence(
    snapshot: PlanningSnapshot, periods: tuple[Period, ...]
) -> Diagnosis | None:
    teacher_ids = impossible_presence_teacher_ids(snapshot, periods)
    if not teacher_ids:
        return None
    return Diagnosis(
        code=DiagnosisCode.TEACHER_PRESENCE_IMPOSSIBLE,
        evidence_kind=EvidenceKind.PROVEN_SCOPE,
        message="No available school day can accommodate these teachers' minimum presence.",
        scope="TEACHER_DAILY_CAPACITY",
        affected_teacher_ids=teacher_ids,
        suggestions=(REVIEW_AVAILABILITY,),
    )


def diagnose_teacher_presence_rules(snapshot: PlanningSnapshot) -> Diagnosis | None:
    """The teachers with a presence minimum, as a hint, never a proof (D09).

    A generation or repair that ends without a schedule may have been blocked by
    a teacher presence rule, but that is not demonstrated. The list names the
    teachers to review and is labelled ``ESTIMATE``.
    """
    teacher_ids = tuple(
        rule.teacher_id
        for rule in snapshot.teacher_presence
        if rule.minimum_minutes is not None and not snapshot.teacher_is_inactive(rule.teacher_id)
    )
    if not teacher_ids:
        return None
    return Diagnosis(
        code=DiagnosisCode.TEACHER_PRESENCE_RULES,
        evidence_kind=EvidenceKind.ESTIMATE,
        message=(
            "The schedule did not fit the teachers with a minimum presence rule; "
            "review their minimum, maximum gap or availability."
        ),
        scope="GLOBAL",
        affected_teacher_ids=teacher_ids,
        suggestions=(REVIEW_AVAILABILITY,),
    )


def _travel_blocked_unplaced(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    periods: tuple[Period, ...],
    assignment: Assignment,
) -> bool:
    """True when a free eligible period exists that only travel or travel-lunch rules out."""
    eligible = eligible_periods(snapshot, assignment, periods)
    if not eligible:
        return False
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    lessons_by_day: dict[date, list[ScheduledLesson]] = defaultdict(list)
    teacher_days: dict[date, list[tuple[Period, int | None]]] = defaultdict(list)
    for lesson in candidate.lessons:
        lessons_by_day[lesson.period.school_date].append(lesson)
        owner = assignments.get(lesson.assignment_id)
        if owner is None:
            continue
        teacher_id = lesson.teacher_id or owner.teacher_id
        if teacher_id == assignment.teacher_id:
            teacher_days[lesson.period.school_date].append(
                (lesson.period, lesson_building(snapshot, lesson))
            )
    opportunities = 0
    for period in eligible:
        day = period.school_date
        day_lessons = lessons_by_day.get(day, ())
        free = True
        for lesson in day_lessons:
            if not period.overlaps(lesson.period):
                continue
            owner = assignments.get(lesson.assignment_id)
            teacher_id = lesson.teacher_id or (owner.teacher_id if owner is not None else None)
            if teacher_id == assignment.teacher_id or (
                owner is not None and set(owner.class_ids) & set(assignment.class_ids)
            ):
                free = False
                break
        if not free:
            continue
        rooms = [
            room_id
            for room_id in available_rooms(snapshot, assignment, period)
            if not any(
                lesson.room_id == room_id and period.overlaps(lesson.period)
                for lesson in day_lessons
            )
        ]
        if not rooms:
            continue
        existing = teacher_days.get(day, [])
        for room in rooms:
            trial = [*existing, (period, option_building(snapshot, assignment, room, period))]
            if travel_violation_for_placements(snapshot, trial) is not None:
                continue
            if not teacher_day_lunch_complies(snapshot, assignment.teacher_id, day, trial):
                if not teacher_day_lunch_complies(
                    snapshot,
                    assignment.teacher_id,
                    day,
                    [(day_period, None) for day_period, _building in trial],
                ):
                    return False
                continue
            return False
        opportunities += 1
    return opportunities > 0


@dataclass
class _LessonBusyIndex:
    """Candidate lessons indexed by day for teacher/class periods and occupied rooms."""

    teacher_busy: Mapping[tuple[int, date], tuple[Period, ...]]
    class_busy: Mapping[tuple[int, date], tuple[Period, ...]]
    day_lessons: Mapping[date, tuple[tuple[int, Period], ...]]
    _occupied_at: dict[tuple, frozenset[int]] = field(default_factory=dict)

    def busy(self, assignment: Assignment, period: Period) -> bool:
        day = period.school_date
        rows = self.teacher_busy.get((assignment.teacher_id, day), ())
        if any(period.overlaps(other) for other in rows):
            return True
        return any(
            period.overlaps(other)
            for class_id in assignment.class_ids
            for other in self.class_busy.get((class_id, day), ())
        )

    def occupied_at(self, period: Period) -> frozenset[int]:
        key = (period.school_date, period.start_utc, period.end_utc)
        found = self._occupied_at.get(key)
        if found is None:
            found = frozenset(
                room_id
                for room_id, other in self.day_lessons.get(period.school_date, ())
                if period.overlaps(other)
            )
            self._occupied_at[key] = found
        return found

    def room_occupied(self, room_id: int, period: Period) -> bool:
        return room_id in self.occupied_at(period)


def _candidate_lesson_index(
    candidate: CandidateSchedule, assignments: Mapping[int, Assignment]
) -> _LessonBusyIndex:
    teacher_busy: dict[tuple[int, date], list[Period]] = defaultdict(list)
    class_busy: dict[tuple[int, date], list[Period]] = defaultdict(list)
    day_lessons: dict[date, list[tuple[int, Period]]] = defaultdict(list)
    for lesson in candidate.lessons:
        owner = assignments.get(lesson.assignment_id)
        if owner is None:
            continue
        day = lesson.period.school_date
        teacher_busy[(lesson.teacher_id or owner.teacher_id, day)].append(lesson.period)
        for class_id in owner.class_ids:
            class_busy[(class_id, day)].append(lesson.period)
        day_lessons[day].append((lesson.room_id, lesson.period))
    return _LessonBusyIndex(
        teacher_busy={key: tuple(rows) for key, rows in teacher_busy.items()},
        class_busy={key: tuple(rows) for key, rows in class_busy.items()},
        day_lessons={key: tuple(rows) for key, rows in day_lessons.items()},
    )


def unplaced_room_causes(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    periods: tuple[Period, ...],
    *,
    index: _LessonBusyIndex | None = None,
) -> dict[tuple[int, int], tuple[DiagnosisCode, str]]:
    """Room rule behind each unplaced unit whose every otherwise free hour lost its room."""
    rules = snapshot.school_rules
    if not candidate.unplaced or rules is None or not rules.room_choices:
        return {}
    baseline = replace(snapshot, school_rules=replace(rules, room_choices=()))
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    if index is None:
        index = _candidate_lesson_index(candidate, assignments)

    def has_free_room(source: PlanningSnapshot, assignment: Assignment, period: Period) -> bool:
        return any(
            not index.room_occupied(room_id, period)
            for room_id in available_rooms(source, assignment, period)
        )

    resolved: dict[int, tuple[DiagnosisCode, str] | None] = {}

    def cause_for(assignment: Assignment) -> tuple[DiagnosisCode, str] | None:
        identity = assignment.assignment_id
        if identity in resolved:
            return resolved[identity]
        eligible = eligible_periods(baseline, assignment, periods)
        blocked: list[RoomChoice | None] = []
        result: tuple[DiagnosisCode, str] | None = None
        for period in eligible:
            if index.busy(assignment, period):
                continue
            if has_free_room(snapshot, assignment, period):
                break
            if has_free_room(baseline, assignment, period):
                blocked.append(rules.rooms_on(identity, period.school_date))
        else:
            if blocked:
                choices = [choice for choice in blocked if choice is not None]
                if choices and all(choice.too_small for choice in choices):
                    detail = next(
                        (row for choice in choices for row in choice.too_small_detail),
                        "",
                    )
                    result = (DiagnosisCode.ROOM_TOO_SMALL, detail)
                else:
                    sentence = next(
                        (choice.sentence for choice in choices if choice.sentence),
                        "",
                    )
                    result = (DiagnosisCode.ROOM_RULE, sentence)
        resolved[identity] = result
        return result

    found: dict[tuple[int, int], tuple[DiagnosisCode, str]] = {}
    for entry in candidate.unplaced:
        assignment = assignments.get(entry.assignment_id)
        if assignment is None:
            continue
        cause = cause_for(assignment)
        if cause is not None:
            found[(entry.assignment_id, entry.module_id)] = cause
    return found


def _capacity_cause(cap: CapacityCheck, assignment: Assignment) -> DiagnosisCode | None:
    if cap.teacher_deficits.get(assignment.teacher_id, 0) > 0:
        return DiagnosisCode.INSUFFICIENT_TEACHER_TIME
    if any(cap.class_deficits.get(class_id, 0) > 0 for class_id in assignment.class_ids):
        return DiagnosisCode.INSUFFICIENT_CLASS_TIME
    if cap.deficits.get(assignment.assignment_id, 0) > 0:
        return DiagnosisCode.INSUFFICIENT_INTERSECTION
    return None


class _BaselineCapacity:
    """Capacity causes proven on the snapshot without assignment blocks, on demand."""

    def __init__(
        self,
        snapshot: PlanningSnapshot,
        base: PlanningSnapshot,
        periods: tuple[Period, ...],
        eligible: dict[int, tuple[Period, ...]],
    ) -> None:
        self._snapshot = snapshot
        self._base = base
        self._periods = periods
        self._eligible = eligible
        self._teacher: dict[int, bool] = {}
        self._class: dict[int, bool] = {}
        self._rows = [
            (row, residual_minutes(snapshot, row.assignment_id))
            for row in snapshot.assignments
            if not snapshot.teacher_is_inactive(row.teacher_id)
        ]

    def _free(self, assignment: Assignment) -> tuple[Period, ...]:
        identity = assignment.assignment_id
        if identity not in self._eligible:
            self._eligible[identity] = eligible_periods(self._base, assignment, self._periods)
        return self._eligible[identity]

    def _union(self, rows: list[tuple[Assignment, int]]) -> int:
        union: dict[tuple, int] = {}
        for row, _remaining in rows:
            for period in self._free(row):
                union[(period.start_utc, period.end_utc)] = period.duration_minutes
        return sum(union.values())

    def _teacher_cause(self, teacher_id: int) -> bool:
        found = self._teacher.get(teacher_id)
        if found is None:
            rows = [
                (row, remaining)
                for row, remaining in self._rows
                if row.teacher_id == teacher_id and remaining > 0
            ]
            remaining = sum(value for _, value in rows)
            deficits = sum(
                max(0, value - sum(period.duration_minutes for period in self._free(row)))
                for row, value in rows
            )
            found = remaining - self._union(rows) > deficits
            self._teacher[teacher_id] = found
        return found

    def _class_cause(self, class_id: int) -> bool:
        found = self._class.get(class_id)
        if found is None:
            rows = [
                (row, remaining)
                for row, remaining in self._rows
                if class_id in row.class_ids and remaining > 0
            ]
            found = sum(value for _, value in rows) > self._union(rows)
            self._class[class_id] = found
        return found

    def _assignment_cause(self, assignment: Assignment) -> bool:
        remaining = residual_minutes(self._snapshot, assignment.assignment_id)
        return (
            remaining > 0
            and sum(period.duration_minutes for period in self._free(assignment)) < remaining
        )

    def cause(self, assignment: Assignment) -> DiagnosisCode | None:
        if self._teacher_cause(assignment.teacher_id):
            return DiagnosisCode.INSUFFICIENT_TEACHER_TIME
        if any(self._class_cause(class_id) for class_id in assignment.class_ids):
            return DiagnosisCode.INSUFFICIENT_CLASS_TIME
        if self._assignment_cause(assignment):
            return DiagnosisCode.INSUFFICIENT_INTERSECTION
        return None


def unplaced_cause_map(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    periods: tuple[Period, ...],
    *,
    capacity: CapacityCheck | None = None,
    teacher_rules: Mapping[tuple[int, int], str] | None = None,
    room_causes: Mapping[tuple[int, int], tuple[DiagnosisCode, str]] | None = None,
) -> dict[tuple[int, int], DiagnosisCode]:
    """Classify each unplaced (assignment_id, module_id) with the most specific cause."""
    if not candidate.unplaced:
        return {}
    rules = snapshot.school_rules
    base = (
        replace(snapshot, school_rules=replace(rules, assignment_blocks=()))
        if rules is not None and rules.assignment_blocks
        else None
    )
    cap = aggregate_capacity_check(snapshot, periods) if capacity is None else capacity
    baseline_eligible: dict[int, tuple[Period, ...]] = {}
    baseline_capacity = (
        _BaselineCapacity(snapshot, base, periods, baseline_eligible) if base is not None else None
    )
    presence_teacher_ids = {
        rule.teacher_id for rule in snapshot.teacher_presence if rule.minimum_minutes is not None
    }
    eligible_cache: dict[int, tuple[Period, ...]] = {}
    travel_cache: dict[int, bool] = {}
    class_cache: dict[int, DiagnosisCode | None] = {}
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    index = _candidate_lesson_index(candidate, assignments)
    block_refused = _block_refusals(snapshot, candidate, periods, eligible_cache, index=index)
    causes: dict[tuple[int, int], DiagnosisCode] = {}
    if teacher_rules is None:
        teacher_rules = unplaced_rule_sentences(
            snapshot,
            candidate,
            periods,
            eligible_cache,
            index=index,
            baseline_cache=baseline_eligible,
        )
    if room_causes is None:
        room_causes = unplaced_room_causes(snapshot, candidate, periods, index=index)
    for entry in candidate.unplaced:
        assignment = snapshot.assignment_for(entry.assignment_id)
        key = (entry.assignment_id, entry.module_id)
        if assignment is None:
            causes[key] = DiagnosisCode.INSUFFICIENT_INTERSECTION
            continue
        if snapshot.teacher_is_inactive(assignment.teacher_id):
            causes[key] = DiagnosisCode.MODULE_WITHOUT_ACTIVE_TEACHER
            continue
        if key in room_causes:
            causes[key] = room_causes[key][0]
            continue
        if len(assignment.class_ids) > 1:
            if assignment.assignment_id not in eligible_cache:
                eligible_cache[assignment.assignment_id] = eligible_periods(
                    snapshot, assignment, periods
                )
            if not eligible_cache[assignment.assignment_id]:
                if base is not None and key in teacher_rules:
                    if assignment.assignment_id not in baseline_eligible:
                        baseline_eligible[assignment.assignment_id] = eligible_periods(
                            base, assignment, periods
                        )
                    if not baseline_eligible[assignment.assignment_id]:
                        causes[key] = DiagnosisCode.JOINT_NO_COMMON_TIME
                        continue
                else:
                    causes[key] = DiagnosisCode.JOINT_NO_COMMON_TIME
                    continue
        if baseline_capacity is not None and key in teacher_rules:
            proven = baseline_capacity.cause(assignment)
        else:
            proven = _capacity_cause(cap, assignment)
        if proven is not None:
            causes[key] = proven
        elif key in teacher_rules:
            causes[key] = DiagnosisCode.SCHOOL_RULE
        elif rule := _class_rule_cause(
            snapshot, candidate, periods, assignment, eligible_cache, class_cache
        ):
            causes[key] = rule
        elif block_refused(assignment):
            causes[key] = DiagnosisCode.BLOCK_SHAPE
        elif _travel_cause(snapshot, candidate, periods, assignment, travel_cache):
            causes[key] = DiagnosisCode.TRAVEL_BETWEEN_BUILDINGS
        elif assignment.teacher_id in presence_teacher_ids:
            causes[key] = DiagnosisCode.TEACHER_PRESENCE_RULES
        else:
            causes[key] = DiagnosisCode.INSUFFICIENT_INTERSECTION
    return causes


BLOCK_CAUSE_DETAIL = (
    "As horas que faltam não cabem nas regras de blocos ou de concentração desta disciplina."
)


def _block_refusals(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    periods: tuple[Period, ...],
    eligible_cache: dict[int, tuple[Period, ...]],
    *,
    index: _LessonBusyIndex | None = None,
) -> Callable[[Assignment], bool]:
    """Tell, once per assignment, whether block rules refuse every otherwise free hour."""
    gate = BlockGate.of(snapshot)
    if gate is None:
        return lambda assignment: False
    if index is None:
        index = _candidate_lesson_index(
            candidate, {row.assignment_id: row for row in snapshot.assignments}
        )
    for lesson in candidate.lessons:
        gate.add(lesson.assignment_id, lesson.period)

    @cache
    def refused(assignment: Assignment) -> bool:
        identity = assignment.assignment_id
        if identity not in eligible_cache:
            eligible_cache[identity] = eligible_periods(snapshot, assignment, periods)
        found = False
        for period in eligible_cache[identity]:
            if index.busy(assignment, period):
                continue
            if not gate.refuses(assignment, period):
                return False
            found = True
        return found

    return refused


def unplaced_rule_sentences(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    periods: tuple[Period, ...],
    eligible_cache: dict[int, tuple[Period, ...]] | None = None,
    *,
    index: _LessonBusyIndex | None = None,
    baseline_cache: dict[int, tuple[Period, ...]] | None = None,
) -> dict[tuple[int, int], str]:
    """The rule behind each unplaced unit whose every free hour it refuses."""
    if not candidate.unplaced:
        return {}
    rules = snapshot.school_rules
    weeks = TeacherWeeks.of(rules)
    gate = SubjectGate.of(snapshot)
    blocked_ids = (
        frozenset(row.assignment_id for row in rules.assignment_blocks) if rules else frozenset()
    )
    if weeks is None and gate is None and not blocked_ids:
        return {}
    base = (
        replace(snapshot, school_rules=replace(rules, assignment_blocks=()))
        if blocked_ids
        else None
    )
    eligible_cache = {} if eligible_cache is None else eligible_cache
    baseline_cache = {} if baseline_cache is None else baseline_cache
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    if index is None:
        index = _candidate_lesson_index(candidate, assignments)
    if weeks is not None:
        weeks.add_lessons(candidate.lessons, assignments)
    protected_ids = frozenset(row.lesson_id for row in snapshot.protected_lessons)
    if gate is not None:
        for lesson in candidate.lessons:
            if lesson.assignment_id not in assignments:
                continue
            fact = lesson.lesson_id in protected_ids or (
                snapshot.now_utc is not None and lesson.period.start_utc <= snapshot.now_utc
            )
            gate.add(lesson.assignment_id, lesson.period, fact=fact)
    found: dict[tuple[int, int], str] = {}
    refused: dict[int, str | None] = {}
    for entry in candidate.unplaced:
        assignment = assignments.get(entry.assignment_id)
        if assignment is None:
            continue
        identity = assignment.assignment_id
        if identity not in refused:
            if identity not in blocked_ids and weeks is None and gate is None:
                refused[identity] = None
            else:
                if identity in blocked_ids:
                    if identity not in baseline_cache:
                        baseline_cache[identity] = eligible_periods(base, assignment, periods)
                    hours = baseline_cache[identity]
                else:
                    if identity not in eligible_cache:
                        eligible_cache[identity] = eligible_periods(snapshot, assignment, periods)
                    hours = eligible_cache[identity]
                sentence = None
                for period in hours:
                    if index.busy(assignment, period):
                        continue
                    block = rules.block_on(identity, period) if identity in blocked_ids else None
                    limit = (
                        None
                        if weeks is None
                        else weeks.refusing(
                            assignment.teacher_id,
                            assignment.class_ids,
                            period.school_date,
                            period.duration_minutes,
                        )
                    )
                    subject = None if gate is None else gate.refusal_sentence(assignment, period)
                    if block is not None:
                        sentence = block.sentence
                    elif limit is not None:
                        sentence = limit.sentence
                    elif subject is not None:
                        sentence = subject
                    else:
                        sentence = None
                        break
                refused[identity] = sentence
        if (sentence := refused[identity]) is not None:
            found[(entry.assignment_id, entry.module_id)] = sentence
    return found


def _class_rule_cause(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    periods: tuple[Period, ...],
    assignment: Assignment,
    eligible_cache: dict[int, tuple[Period, ...]],
    cache: dict[int, DiagnosisCode | None],
) -> DiagnosisCode | None:
    """The class rule that refuses every hour where teacher and class are still free."""
    identity = assignment.assignment_id
    if identity not in cache:
        cache[identity] = None
        if snapshot.school_rules and snapshot.school_rules.class_hours:
            if identity not in eligible_cache:
                eligible_cache[identity] = eligible_periods(snapshot, assignment, periods)
            cache[identity] = _refusing_class_rule(
                snapshot, candidate, assignment, eligible_cache[identity]
            )
    return cache[identity]


def _refusing_class_rule(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    assignment: Assignment,
    eligible: tuple[Period, ...],
) -> DiagnosisCode | None:
    classes = set(assignment.class_ids)
    days: dict[tuple[int, date], list[ScheduledLesson]] = defaultdict(list)
    weeks: dict[tuple[int, tuple[int, int]], list[ScheduledLesson]] = defaultdict(list)
    busy: dict[date, list[Period]] = defaultdict(list)
    for lesson in candidate.lessons:
        other = snapshot.assignment_for(lesson.assignment_id)
        if other is None:
            continue
        day = lesson.period.school_date
        teacher_id = lesson.teacher_id or other.teacher_id
        if teacher_id == assignment.teacher_id or classes & set(other.class_ids):
            busy[day].append(lesson.period)
        for class_id in classes & set(other.class_ids):
            days[(class_id, day)].append(lesson)
            weeks[(class_id, iso_week_of(day))].append(lesson)
    free: dict[date, list[Period]] = defaultdict(list)
    for period in eligible:
        day = period.school_date
        if not any(period.overlaps(other) for other in busy.get(day, ())):
            free[day].append(period)
    missing: Counter[int] = Counter()
    for entry in candidate.unplaced:
        other = snapshot.assignment_for(entry.assignment_id)
        for class_id in other.class_ids if other else ():
            missing[class_id] += entry.minutes

    @cache
    def fills_day(class_id: int, day: date) -> bool:
        return missing_hours_fill_day(
            snapshot, class_id, days[(class_id, day)], free[day], missing[class_id]
        )

    refusals: Counter[DiagnosisCode] = Counter()
    for period in (row for rows in free.values() for row in rows):
        day = period.school_date
        trial = ScheduledLesson(
            lesson_id=_TRIAL_LESSON,
            assignment_id=assignment.assignment_id,
            period=period,
            room_id=min(assignment.eligible_room_ids, default=1),
            credit_minutes=period.duration_minutes,
            slices=(),
        )
        codes = [
            row.code
            for class_id in assignment.class_ids
            for row in (
                *day_violations(snapshot, class_id, day, [*days[(class_id, day)], trial]),
                *week_violations(snapshot, class_id, [*weeks[(class_id, iso_week_of(day))], trial]),
            )
            # One hour alone is always short: it only refuses a day that the missing hours
            # cannot fill.
            if row.code is not ValidationViolationCode.SHORT_DAY or not fills_day(class_id, day)
        ]
        if not codes:
            return None
        refusals.update(DiagnosisCode(code.value) for code in codes[:1])
    return refusals.most_common(1)[0][0] if refusals else None


def _module_without_active_teacher_diagnosis(assignment: Assignment) -> Diagnosis:
    return Diagnosis(
        code=DiagnosisCode.MODULE_WITHOUT_ACTIVE_TEACHER,
        evidence_kind=EvidenceKind.PROVEN_SCOPE,
        message="The assignment's teacher is inactive; its remaining minutes cannot be placed.",
        scope=f"ASSIGNMENT:{assignment.assignment_id}",
        affected_class_ids=assignment.class_ids,
        affected_subject_id=assignment.subject_id,
        affected_teacher_ids=(assignment.teacher_id,),
    )


def diagnose_inactive_teachers(snapshot: PlanningSnapshot) -> tuple[Diagnosis, ...]:
    """Residual demand of inactive teachers that cannot be placed (W01)."""
    return tuple(
        _module_without_active_teacher_diagnosis(assignment)
        for assignment in snapshot.assignments
        if snapshot.teacher_is_inactive(assignment.teacher_id)
        and residual_minutes(snapshot, assignment.assignment_id) > 0
    )


def _travel_cause(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    periods: tuple[Period, ...],
    assignment: Assignment,
    cache: dict[int, bool],
) -> bool:
    if assignment.assignment_id not in cache:
        cache[assignment.assignment_id] = _travel_blocked_unplaced(
            snapshot, candidate, periods, assignment
        )
    return cache[assignment.assignment_id]


def diagnose_partial(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    periods: tuple[Period, ...],
    *,
    capacity: CapacityCheck | None = None,
) -> tuple[Diagnosis, ...]:
    """Structured diagnoses explaining unplaced demand in a partial candidate."""
    if not candidate.unplaced:
        return ()
    rules = snapshot.school_rules
    sentences = unplaced_rule_sentences(snapshot, candidate, periods)
    base = (
        replace(snapshot, school_rules=replace(rules, assignment_blocks=()))
        if rules is not None and rules.assignment_blocks and sentences
        else snapshot
    )
    if base is snapshot:
        cap = aggregate_capacity_check(snapshot, periods) if capacity is None else capacity
    else:
        cap = aggregate_capacity_check(base, periods)
    room_causes = unplaced_room_causes(snapshot, candidate, periods)
    diagnoses: list[Diagnosis] = list(diagnose_capacity(base, cap, periods))
    if diagnoses and base.school_rules is not None and base.school_rules.room_choices:
        # A deficit that only the room rules create is explained by the rule itself.
        without_rooms = replace(base, school_rules=replace(base.school_rules, room_choices=()))
        proven = {
            (diagnosis.code, diagnosis.scope)
            for diagnosis in diagnose_capacity(
                without_rooms, aggregate_capacity_check(without_rooms, periods), periods
            )
        }
        diagnoses = [row for row in diagnoses if (row.code, row.scope) in proven]
    covered_joint_subjects = {
        d.affected_subject_id for d in diagnoses if d.code is DiagnosisCode.JOINT_NO_COMMON_TIME
    }
    covered_teachers = {
        tid
        for d in diagnoses
        if d.code is DiagnosisCode.INSUFFICIENT_TEACHER_TIME
        for tid in d.affected_teacher_ids
    }
    covered_classes = {
        cid
        for d in diagnoses
        if d.code is DiagnosisCode.INSUFFICIENT_CLASS_TIME
        for cid in d.affected_class_ids
    }
    covered_scopes = {
        d.scope for d in diagnoses if d.code is DiagnosisCode.INSUFFICIENT_INTERSECTION
    }
    covered_travel_teachers: set[int] = set()
    covered_rule_classes: set[int] = set()
    covered_room_scopes: set[str] = set()
    covered_school_scopes: set[str] = set()
    causes = unplaced_cause_map(
        snapshot,
        candidate,
        periods,
        capacity=capacity,
        teacher_rules=sentences,
        room_causes=room_causes,
    )
    for entry in candidate.unplaced:
        assignment = snapshot.assignment_for(entry.assignment_id)
        if assignment is None:
            continue
        key = (entry.assignment_id, entry.module_id)
        cause = causes[key]
        if cause is DiagnosisCode.MODULE_WITHOUT_ACTIVE_TEACHER:
            scope = f"ASSIGNMENT:{assignment.assignment_id}"
            if scope not in covered_scopes:
                diagnoses.append(_module_without_active_teacher_diagnosis(assignment))
                covered_scopes.add(scope)
        elif cause is DiagnosisCode.JOINT_NO_COMMON_TIME:
            if assignment.subject_id not in covered_joint_subjects:
                diagnoses.append(joint_diagnosis(assignment))
                covered_joint_subjects.add(assignment.subject_id)
        elif cause is DiagnosisCode.INSUFFICIENT_TEACHER_TIME:
            if assignment.teacher_id not in covered_teachers:
                diagnoses.append(
                    Diagnosis(
                        code=DiagnosisCode.INSUFFICIENT_TEACHER_TIME,
                        evidence_kind=EvidenceKind.ESTIMATE,
                        message="Teacher capacity was insufficient to place all demand.",
                        scope=f"TEACHER:{assignment.teacher_id}",
                        affected_teacher_ids=(assignment.teacher_id,),
                        suggestions=(REVIEW_AVAILABILITY, REVIEW_END_DATE),
                    )
                )
                covered_teachers.add(assignment.teacher_id)
        elif cause is DiagnosisCode.INSUFFICIENT_CLASS_TIME:
            for cid in assignment.class_ids:
                if cid not in covered_classes:
                    diagnoses.append(
                        Diagnosis(
                            code=DiagnosisCode.INSUFFICIENT_CLASS_TIME,
                            evidence_kind=EvidenceKind.ESTIMATE,
                            message="Class capacity was insufficient to place all demand.",
                            scope=f"CLASS:{cid}",
                            affected_class_ids=(cid,),
                            suggestions=(REVIEW_AVAILABILITY, REVIEW_ROOMS, REVIEW_END_DATE),
                        )
                    )
                    covered_classes.add(cid)
        elif cause in _CLASS_RULE_MESSAGES:
            for cid in assignment.class_ids:
                if cid not in covered_rule_classes:
                    diagnoses.append(
                        Diagnosis(
                            code=cause,
                            evidence_kind=EvidenceKind.ESTIMATE,
                            message=_CLASS_RULE_MESSAGES[cause],
                            scope=f"CLASS:{cid}",
                            affected_class_ids=(cid,),
                            suggestions=(REVIEW_AVAILABILITY, REVIEW_END_DATE),
                        )
                    )
                    covered_rule_classes.add(cid)
        elif cause in (DiagnosisCode.ROOM_RULE, DiagnosisCode.ROOM_TOO_SMALL):
            scope = f"ASSIGNMENT:{assignment.assignment_id}"
            if scope not in covered_room_scopes:
                detail = room_causes.get(key, (None, ""))[1]
                message = detail or (
                    "Uma regra de sala impediu colocar as horas restantes."
                    if cause is DiagnosisCode.ROOM_RULE
                    else "As salas permitidas pelas regras não têm lugares suficientes."
                )
                diagnoses.append(
                    Diagnosis(
                        code=cause,
                        evidence_kind=EvidenceKind.PROVEN_SCOPE,
                        message=message,
                        scope=scope,
                        affected_class_ids=assignment.class_ids,
                        affected_subject_id=assignment.subject_id,
                        affected_teacher_ids=(assignment.teacher_id,),
                        suggestions=(REVIEW_ROOMS,),
                    )
                )
                covered_room_scopes.add(scope)
        elif cause is DiagnosisCode.TEACHER_PRESENCE_RULES:
            if assignment.teacher_id not in covered_teachers:
                diagnoses.append(
                    Diagnosis(
                        code=DiagnosisCode.TEACHER_PRESENCE_RULES,
                        evidence_kind=EvidenceKind.ESTIMATE,
                        message=(
                            "Teacher presence rules may have prevented placing remaining demand."
                        ),
                        scope=f"TEACHER:{assignment.teacher_id}",
                        affected_class_ids=assignment.class_ids,
                        affected_subject_id=assignment.subject_id,
                        affected_teacher_ids=(assignment.teacher_id,),
                        suggestions=(REVIEW_AVAILABILITY,),
                    )
                )
                covered_teachers.add(assignment.teacher_id)
        elif cause is DiagnosisCode.TRAVEL_BETWEEN_BUILDINGS:
            if assignment.teacher_id not in covered_travel_teachers:
                diagnoses.append(
                    Diagnosis(
                        code=DiagnosisCode.TRAVEL_BETWEEN_BUILDINGS,
                        evidence_kind=EvidenceKind.ESTIMATE,
                        message=(
                            "Travel time between buildings prevented placing remaining demand."
                        ),
                        scope=f"TEACHER:{assignment.teacher_id}",
                        affected_class_ids=assignment.class_ids,
                        affected_subject_id=assignment.subject_id,
                        affected_teacher_ids=(assignment.teacher_id,),
                        suggestions=(REVIEW_AVAILABILITY,),
                    )
                )
                covered_travel_teachers.add(assignment.teacher_id)
        elif cause is DiagnosisCode.SCHOOL_RULE:
            scope = f"ASSIGNMENT:{assignment.assignment_id}"
            if scope not in covered_school_scopes:
                diagnoses.append(
                    Diagnosis(
                        code=DiagnosisCode.SCHOOL_RULE,
                        evidence_kind=EvidenceKind.PROVEN_SCOPE,
                        message=sentences.get(key)
                        or "Uma regra da escola impediu colocar as horas restantes.",
                        scope=scope,
                        affected_class_ids=assignment.class_ids,
                        affected_subject_id=assignment.subject_id,
                        affected_teacher_ids=(assignment.teacher_id,),
                        suggestions=(REVIEW_AVAILABILITY, REVIEW_END_DATE),
                    )
                )
                covered_school_scopes.add(scope)
        else:
            scope = f"ASSIGNMENT:{assignment.assignment_id}"
            if scope not in covered_scopes:
                diagnoses.append(
                    Diagnosis(
                        code=DiagnosisCode.INSUFFICIENT_INTERSECTION,
                        evidence_kind=EvidenceKind.ESTIMATE,
                        message=(
                            f"{entry.minutes} minute(s) could not be placed under the current "
                            "availability, rooms and date limits."
                        ),
                        scope=scope,
                        affected_class_ids=assignment.class_ids,
                        affected_subject_id=assignment.subject_id,
                        affected_teacher_ids=(assignment.teacher_id,),
                        suggestions=(REVIEW_AVAILABILITY, REVIEW_ROOMS, REVIEW_END_DATE),
                    )
                )
                covered_scopes.add(scope)
    return tuple(diagnoses)


def places_no_new_lesson(snapshot: PlanningSnapshot, candidate: CandidateSchedule) -> bool:
    """Residual demand exists but the candidate adds nothing beyond protected lessons.

    Such a candidate would publish an empty proposal, so it is never partial.
    """
    protected = {lesson.lesson_id for lesson in snapshot.protected_lessons}
    return all(lesson.lesson_id in protected for lesson in candidate.lessons) and any(
        not snapshot.teacher_is_inactive(assignment.teacher_id)
        and residual_minutes(snapshot, assignment.assignment_id) > 0
        for assignment in snapshot.assignments
    )


def _school_days_needed(minutes: int, weekly_minutes: int, school_weekdays: int) -> int:
    """School days (calendar weekdays of the grid) that fit ``minutes`` at a weekly capacity."""
    if minutes <= 0 or weekly_minutes <= 0:
        return 0
    return -(-minutes * school_weekdays // weekly_minutes)


def estimate_extra_school_days_by_class(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    periods: tuple[Period, ...],
) -> dict[int, int]:
    """Additional school days each incomplete class needs (not calendar days).

    A class needs the larger of two bounds: its own unplaced minutes against the
    weekly pattern of periods where it can attend, and, for every teacher in its
    unplaced rows, that teacher's total unplaced minutes against the periods
    where the teacher can teach. Weekly capacity is spread over the school days
    of the grid, so a class available only some weekdays needs proportionally
    more school days.
    """
    incomplete = incomplete_class_ids(snapshot, candidate)
    if not incomplete:
        return {}
    school_weekdays = len({slot.day_of_week for slot in snapshot.grid_slots})
    unplaced_by_class: dict[int, int] = {}
    unplaced_by_teacher: dict[int, int] = {}
    teachers_by_class: dict[int, set[int]] = {}
    for entry in candidate.unplaced:
        assignment = snapshot.assignment_for(entry.assignment_id)
        if assignment is None or snapshot.teacher_is_inactive(assignment.teacher_id):
            continue
        unplaced_by_teacher[assignment.teacher_id] = (
            unplaced_by_teacher.get(assignment.teacher_id, 0) + entry.minutes
        )
        for class_id in assignment.class_ids:
            unplaced_by_class[class_id] = unplaced_by_class.get(class_id, 0) + entry.minutes
            teachers_by_class.setdefault(class_id, set()).add(assignment.teacher_id)
    relevant = [
        assignment
        for assignment in snapshot.assignments
        if not snapshot.teacher_is_inactive(assignment.teacher_id)
        and residual_minutes(snapshot, assignment.assignment_id) > 0
        and (
            assignment.teacher_id in unplaced_by_teacher
            or any(class_id in unplaced_by_class for class_id in assignment.class_ids)
        )
    ]
    weekly_slots: dict[int, set[tuple]] = {}
    slot_minutes: dict[tuple, int] = {}
    for assignment in relevant:
        slots: set[tuple] = set()
        for period in eligible_periods(snapshot, assignment, periods):
            slot = (period.school_date.weekday(), period.start_local, period.end_local)
            slots.add(slot)
            slot_minutes[slot] = period.duration_minutes
        weekly_slots[assignment.assignment_id] = slots

    def weekly_capacity(assignment_ids: list[int]) -> int:
        union = {slot for aid in assignment_ids for slot in weekly_slots[aid]}
        return sum(slot_minutes[slot] for slot in union)

    estimates: dict[int, int] = {}
    for class_id in incomplete:
        class_assignments = [a.assignment_id for a in relevant if class_id in a.class_ids]
        bounds = [
            _school_days_needed(
                unplaced_by_class.get(class_id, 0),
                weekly_capacity(class_assignments),
                school_weekdays,
            )
        ]
        for teacher_id in teachers_by_class.get(class_id, ()):
            teacher_assignments = [a.assignment_id for a in relevant if a.teacher_id == teacher_id]
            bounds.append(
                _school_days_needed(
                    unplaced_by_teacher[teacher_id],
                    weekly_capacity(teacher_assignments),
                    school_weekdays,
                )
            )
        estimates[class_id] = max(bounds)
    return estimates
