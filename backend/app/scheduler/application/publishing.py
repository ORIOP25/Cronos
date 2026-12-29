"""Pure construction of proposal payloads: product metrics and the diff.

The persisted proposal separates physical changes (positions and rooms) from
modular projections, so the school interface can explain "the lesson moved" in
a different way from "the planned module changed". Nothing here touches the
database, the solver or the clock.
"""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    PlanningSnapshot,
    ScheduledLesson,
    incomplete_class_ids,
)
from app.scheduler.domain.candidate_validation import ValidationReport
from app.scheduler.domain.capacity import CapacityCheck, is_physically_protected
from app.scheduler.domain.debt import RecoveryAllocation
from app.scheduler.domain.diagnostics import (
    BLOCK_CAUSE_DETAIL,
    Diagnosis,
    DiagnosisCode,
    UnplacedExplanation,
    estimate_extra_school_days_by_class,
    explain_unplaced,
)
from app.scheduler.domain.home_rooms import avoidable_room_changes, home_room_misses
from app.scheduler.domain.priority_metrics import measure_priority_metrics
from app.scheduler.domain.quality import InitialQualityMetrics, SearchEvidence
from app.scheduler.domain.recovery import RecoveryQualityMetrics
from app.scheduler.domain.results import OUTCOME_COMPLETE, OUTCOME_PARTIAL
from app.scheduler.domain.rule_primitives import GroupLesson
from app.scheduler.domain.rule_shortfalls import (
    ScheduleException,
    rule_shortfalls,
    schedule_exceptions,
)

WARNING_AFTER_PREFERENCE = "COMPLETION_AFTER_PREFERENCE"
WARNING_SEARCH_INTERRUPTED = "SEARCH_INTERRUPTED"
WARNING_PAST_LESSON_WITHOUT_CREDIT = "PAST_LESSON_WITHOUT_CREDIT"


@dataclass(frozen=True)
class ProposalPayload:
    """Everything the persistence layer needs to store one proposal."""

    metrics: Mapping[str, Any]
    diff: Mapping[str, Any]


def _lesson_position(lesson: ScheduledLesson) -> tuple[Any, Any, Any]:
    return (
        lesson.period.school_date,
        lesson.period.start_local,
        lesson.period.end_local,
    )


def _lesson_summary(lesson: ScheduledLesson | None) -> dict[str, Any] | None:
    if lesson is None:
        return None
    return {
        "lesson_id": lesson.lesson_id,
        "date": lesson.period.school_date.isoformat(),
        "start": lesson.period.start_local.strftime("%H:%M"),
        "end": lesson.period.end_local.strftime("%H:%M"),
        "room_id": lesson.room_id,
        "credit_minutes": lesson.credit_minutes,
    }


def _slices_summary(lesson: ScheduledLesson) -> list[dict[str, int]]:
    return [
        {
            "module_id": row.module_id,
            "offset_minutes": row.offset_minutes,
            "minutes": row.credit_minutes,
        }
        for row in sorted(lesson.slices, key=lambda row: (row.offset_minutes, row.module_id))
    ]


def _class_entries(assignment: Assignment) -> list[dict[str, Any]]:
    """One diff row per member class; joint rows also list every sibling class."""
    class_ids = list(assignment.class_ids)
    if len(class_ids) == 1:
        return [{"class_id": class_ids[0]}]
    return [{"class_id": class_id, "joint_class_ids": class_ids} for class_id in class_ids]


def _published(snapshot: PlanningSnapshot) -> tuple[ScheduledLesson, ...]:
    """The baseline as published: a day swap changes where some lessons stand (W27)."""
    return tuple(
        snapshot.relocated_from.get(lesson.lesson_id, lesson)
        for lesson in snapshot.baseline_lessons
    )


def _group_row(change: str, before: GroupLesson | None, after: GroupLesson | None) -> dict:
    def summary(lesson: GroupLesson | None) -> dict[str, Any] | None:
        if lesson is None:
            return None
        return {
            "date": lesson.period.school_date.isoformat(),
            "start": lesson.period.start_local.strftime("%H:%M"),
            "end": lesson.period.end_local.strftime("%H:%M"),
            "room_id": lesson.room_id,
        }

    return {
        "change_type": change,
        "group_id": (after or before).group_id,
        "group_name": None,  # the read layer names it: a plan carries no names
        "before": summary(before),
        "after": summary(after),
    }


def diff_group_lessons(
    snapshot: PlanningSnapshot, published: Sequence[GroupLesson]
) -> list[dict[str, Any]]:
    """What changes in the group lessons that are still open, by group and time."""
    rules = snapshot.school_rules

    def still_open(lessons: Iterable[GroupLesson]) -> list[GroupLesson]:
        return sorted(
            (row for row in lessons if not is_physically_protected(snapshot, row.period)),
            key=lambda row: (row.group_id, row.period.start_utc),
        )

    def same_time(row: GroupLesson) -> tuple:
        return row.group_id, row.period.start_utc, row.period.end_utc

    def same_week(row: GroupLesson) -> tuple:
        return row.group_id, *row.period.school_date.isocalendar()[:2]

    old = {same_time(row): row for row in still_open(published)}
    rows = []
    new = []
    for lesson in still_open(rules.group_lessons if rules else ()):
        before = old.pop(same_time(lesson), None)
        if before is None:
            new.append(lesson)
        elif before.room_id != lesson.room_id:
            rows.append(_group_row("ROOM_CHANGED", before, lesson))
    left: dict[tuple, list[GroupLesson]] = {}
    for lesson in old.values():
        left.setdefault(same_week(lesson), []).append(lesson)
    for lesson in new:
        waiting = left.get(same_week(lesson))
        before = waiting.pop(0) if waiting else None
        rows.append(_group_row("MOVED" if before else "ADDED", before, lesson))
    rows += [_group_row("REMOVED", row, None) for waiting in left.values() for row in waiting]

    def order(row: dict) -> tuple:
        place = row["after"] or row["before"]
        return row["group_id"], place["date"], place["start"]

    return sorted(rows, key=order)


def build_diff(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    published_groups: Sequence[GroupLesson] = (),
) -> dict[str, Any]:
    """Physical changes and modular projection updates against the baseline."""
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    protected = {lesson.lesson_id for lesson in snapshot.protected_lessons}
    # A lesson that a day swap moved is compared with where it was published, even
    # inside the window.
    protected -= snapshot.relocated_from.keys()
    base = [lesson for lesson in _published(snapshot) if lesson.lesson_id not in protected]
    planned = [lesson for lesson in candidate.lessons if lesson.lesson_id not in protected]
    by_lesson_id: dict[int, deque[int]] = {}
    by_position: dict[tuple[int, Any, Any], deque[int]] = {}
    for index, row in enumerate(base):
        by_lesson_id.setdefault(row.lesson_id, deque()).append(index)
        by_position.setdefault(
            (row.assignment_id, row.period.start_utc, row.period.end_utc), deque()
        ).append(index)
    remaining = set(range(len(base)))

    def peek(rows: deque[int] | None) -> int | None:
        if rows is None:
            return None
        while rows and rows[0] not in remaining:
            rows.popleft()
        return rows[0] if rows else None

    physical: list[dict[str, Any]] = []
    modular: list[dict[str, Any]] = []
    counts = {
        "added": 0,
        "removed": 0,
        "moved": 0,
        "room_changed": 0,
        "modular_updates": 0,
    }
    for lesson in planned:
        source_index = None
        if lesson.source_lesson_id is not None:
            source_index = peek(by_lesson_id.get(lesson.source_lesson_id))
        if source_index is None:
            source_index = peek(by_lesson_id.get(lesson.lesson_id))
        if source_index is None:
            source_index = peek(
                by_position.get(
                    (lesson.assignment_id, lesson.period.start_utc, lesson.period.end_utc)
                )
            )
        assignment = assignments.get(lesson.assignment_id)
        if assignment is None:
            continue
        source = base[source_index] if source_index is not None else None
        if source is None:
            counts["added"] += 1
            for entry in _class_entries(assignment):
                physical.append(
                    {
                        "change_type": "ADDED",
                        "lesson_id": lesson.lesson_id,
                        "subject_id": assignment.subject_id,
                        **entry,
                        "before": None,
                        "after": _lesson_summary(lesson),
                    }
                )
            continue
        remaining.discard(source_index)
        before = _lesson_summary(source)
        after = _lesson_summary(lesson)
        if _lesson_position(source) != _lesson_position(lesson):
            counts["moved"] += 1
            for entry in _class_entries(assignment):
                physical.append(
                    {
                        "change_type": "MOVED",
                        "lesson_id": source.lesson_id,
                        "subject_id": assignment.subject_id,
                        **entry,
                        "before": before,
                        "after": after,
                    }
                )
        elif source.room_id != lesson.room_id:
            counts["room_changed"] += 1
            for entry in _class_entries(assignment):
                physical.append(
                    {
                        "change_type": "ROOM_CHANGED",
                        "lesson_id": source.lesson_id,
                        "subject_id": assignment.subject_id,
                        **entry,
                        "before": before,
                        "after": after,
                    }
                )
        before_slices = _slices_summary(source)
        after_slices = _slices_summary(lesson)
        if before_slices != after_slices:
            counts["modular_updates"] += 1
            for entry in _class_entries(assignment):
                modular.append(
                    {
                        "lesson_id": lesson.lesson_id,
                        "subject_id": assignment.subject_id,
                        **entry,
                        "before": before_slices,
                        "after": after_slices,
                    }
                )
    for index in sorted(remaining, key=lambda i: (base[i].period.start_utc, base[i].lesson_id)):
        lesson = base[index]
        assignment = assignments.get(lesson.assignment_id)
        if assignment is None:
            continue
        counts["removed"] += 1
        for entry in _class_entries(assignment):
            physical.append(
                {
                    "change_type": "REMOVED",
                    "lesson_id": lesson.lesson_id,
                    "subject_id": assignment.subject_id,
                    **entry,
                    "before": _lesson_summary(lesson),
                    "after": None,
                }
            )
    physical.sort(key=lambda row: (row["class_id"], row["subject_id"], row["lesson_id"]))
    modular.sort(key=lambda row: (row["class_id"], row["subject_id"], row["lesson_id"]))
    groups = diff_group_lessons(snapshot, published_groups)
    counts["group_changes"] = len(groups)
    return {
        "groups": groups,
        "is_first_generation": not snapshot.baseline_lessons,
        "physical": physical,
        "modular": modular,
        "counts": counts,
    }


def plan_recovery_allocations(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    *,
    claim_order: Sequence[int] | None = None,
) -> tuple[RecoveryAllocation, ...]:
    """Reserve open debt on the candidate lessons, oldest claim first.

    The plan links each open claim to the lessons of its own assignment that
    carry the residual minutes. Per-lesson reserved minutes never exceed the
    lesson credit and per-claim reserved minutes never exceed the open debt.
    Reservations are a plan: executing a lesson is what credits progress.
    """
    if snapshot.active_version_id is None or not snapshot.open_debt_minutes:
        return ()
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    lessons_by_assignment: dict[int, list[ScheduledLesson]] = {}
    protected_ids = {row.lesson_id for row in snapshot.protected_lessons}
    for lesson in candidate.lessons:
        if lesson.assignment_id not in assignments:
            continue
        lessons_by_assignment.setdefault(lesson.assignment_id, []).append(lesson)
    for lessons in lessons_by_assignment.values():
        lessons.sort(key=lambda row: (row.period.start_utc, row.lesson_id))
    ordered_claims = (
        list(claim_order) if claim_order is not None else sorted(snapshot.open_debt_minutes)
    )
    if set(ordered_claims) != set(snapshot.open_debt_minutes):
        raise ValueError("Claim order must list exactly the open debt claims.")
    unplaced: Counter[int] = Counter()
    for entry in candidate.unplaced:
        unplaced[entry.assignment_id] += entry.minutes
    # Each class of a joint lesson misses the hours left to place, with its own debt.
    unplaced_used: Counter[tuple[int, int | None]] = Counter()
    used_by_lesson: dict[tuple[int, int | None], int] = {}
    reservations: list[RecoveryAllocation] = []
    for claim_id in ordered_claims:
        assignment_id = snapshot.claim_assignments[claim_id]
        claim_class = snapshot.claim_classes.get(claim_id)
        if claim_class is None:
            owner = assignments.get(assignment_id)
            claim_class = owner.class_ids[0] if owner is not None else None
        remaining = snapshot.open_debt_minutes[claim_id]
        for lesson in lessons_by_assignment.get(assignment_id, ()):
            if remaining <= 0:
                break
            member_classes = (
                lesson.class_ids
                if lesson.class_ids is not None
                else assignments[assignment_id].class_ids
            )
            if claim_class is not None and claim_class not in member_classes:
                continue
            used = used_by_lesson.get((lesson.lesson_id, claim_class), 0)
            capacity = lesson.credit_minutes - used
            if lesson.lesson_id in protected_ids or is_physically_protected(
                snapshot, lesson.period
            ):
                # Carry a committed recovery without adding new reservations
                # inside the frozen window.
                committed = sum(
                    row.minutes
                    for row in snapshot.reservations
                    if row.version_id == snapshot.active_version_id
                    and row.lesson_id == lesson.lesson_id
                    and row.claim_id == claim_id
                )
                capacity = min(capacity, committed)
            if capacity <= 0:
                continue
            take = min(remaining, capacity)
            used_by_lesson[(lesson.lesson_id, claim_class)] = used + take
            remaining -= take
            reservations.append(
                RecoveryAllocation(snapshot.active_version_id, lesson.lesson_id, claim_id, take)
            )
        if remaining > 0:
            unplaced_used[assignment_id, claim_class] += remaining
            if unplaced_used[assignment_id, claim_class] > unplaced.get(assignment_id, 0):
                raise ValueError("Open debt exceeds the candidate credit for its assignment.")
    return tuple(reservations)


def evidence_to_dict(evidence: SearchEvidence | None) -> dict[str, Any] | None:
    """Full typed evidence so every quality claim can be replayed later."""
    if evidence is None:
        return None
    return {
        "objective_scope": evidence.objective_scope,
        "certified_stages": evidence.certified_stages,
        "stop_reason": evidence.stop_reason,
        "rounds": evidence.rounds,
        "proposals_excluded": evidence.proposals_excluded,
        "relaxation_bound": evidence.relaxation_bound,
        "relaxation_incumbent": evidence.relaxation_incumbent,
        "relaxation_proven": evidence.relaxation_proven,
        "relaxation_scope": evidence.relaxation_scope,
        "stages": [
            {
                "stage": stage.stage,
                "value": stage.value,
                "proven": stage.proven,
                "reused": stage.reused,
            }
            for stage in evidence.stages
        ],
    }


def diagnostics_summary(diagnoses: tuple[Diagnosis, ...]) -> list[dict[str, Any]]:
    """The stable JSON shape stored for a failed job and shown in a proposal."""
    return [
        {
            "code": diagnosis.code.value,
            "message": diagnosis.message,
            "suggestions": list(diagnosis.suggestions),
            "minimum_missing_minutes": diagnosis.minimum_missing_minutes,
            "affected_class_ids": list(diagnosis.affected_class_ids),
            "affected_subject_id": diagnosis.affected_subject_id,
            "affected_teacher_ids": list(diagnosis.affected_teacher_ids),
        }
        for diagnosis in diagnoses
    ]


def _partial_metrics(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule | None,
    periods: tuple[Period, ...] | None,
    capacity: CapacityCheck | None,
    explanation: UnplacedExplanation | None = None,
) -> dict[str, Any]:
    """Unplaced demand, its causes and the extra school days; empty for complete candidates."""
    if candidate is None or not candidate.unplaced:
        return {}
    if periods is None:
        raise ValueError("Periods are required to describe unplaced demand.")
    if explanation is None:
        explanation = explain_unplaced(snapshot, candidate, periods, capacity=capacity)
    sentences, room_causes = explanation.sentences, explanation.room_causes
    causes = explanation.causes
    rows: list[dict[str, Any]] = []
    for entry in candidate.unplaced:
        assignment = snapshot.assignment_for(entry.assignment_id)
        rows.append(
            {
                "assignment_id": entry.assignment_id,
                "class_ids": list(assignment.class_ids) if assignment else [],
                "subject_id": assignment.subject_id if assignment else None,
                "teacher_id": assignment.teacher_id if assignment else None,
                "module_id": entry.module_id,
                "minutes": entry.minutes,
                "cause_code": causes[(entry.assignment_id, entry.module_id)].value,
            }
        )
        key = (entry.assignment_id, entry.module_id)
        detail = entry.cause_detail
        if detail is None and causes[key] is DiagnosisCode.SCHOOL_RULE:
            detail = sentences.get(key)
        if detail is None and causes[key] is DiagnosisCode.BLOCK_SHAPE:
            detail = BLOCK_CAUSE_DETAIL
        if detail is None and causes[key] in (
            DiagnosisCode.ROOM_RULE,
            DiagnosisCode.ROOM_TOO_SMALL,
        ):
            detail = room_causes.get(key, (None, ""))[1]
        if detail:
            rows[-1]["cause_detail"] = detail
    return {
        "incomplete_class_ids": list(incomplete_class_ids(snapshot, candidate)),
        "unplaced_total_minutes": sum(entry.minutes for entry in candidate.unplaced),
        "unplaced": rows,
        "extra_school_days_by_class": {
            str(class_id): days
            for class_id, days in estimate_extra_school_days_by_class(
                snapshot, candidate, periods
            ).items()
        },
    }


def _rule_outcomes(
    snapshot: PlanningSnapshot, candidate: CandidateSchedule | None
) -> dict[str, list[dict[str, Any]]]:
    if candidate is None:
        return {"rule_shortfalls": [], "exceptions": []}
    return {
        "rule_shortfalls": [asdict(row) for row in rule_shortfalls(snapshot, candidate)],
        "exceptions": [_exception_row(row) for row in schedule_exceptions(snapshot, candidate)],
    }


def _exception_row(row: ScheduleException) -> dict[str, Any]:
    return {
        **{key: value for key, value in asdict(row).items() if value is not None},
        "day": row.day.isoformat(),
    }


def _base_metrics(
    snapshot: PlanningSnapshot,
    report: ValidationReport,
    evidence: SearchEvidence | None,
    *,
    disruption_cost: int,
    changed_lessons: int,
    candidate: CandidateSchedule | None = None,
    periods: tuple[Period, ...] | None = None,
    capacity: CapacityCheck | None = None,
    explanation: UnplacedExplanation | None = None,
) -> dict[str, Any]:
    completion_dates = dict(report.completion_dates)
    preferred = snapshot.preferred_end_date
    if completion_dates:
        latest = max(completion_dates.values())
        latest_iso: str | None = latest.isoformat()
        margin_days: int | None = (preferred - latest).days
        excess_days = max(0, (latest - preferred).days)
        after = sorted(class_id for class_id, day in completion_dates.items() if day > preferred)
    else:
        latest_iso = None
        margin_days = None
        excess_days = 0
        after = []
    partial = _partial_metrics(snapshot, candidate, periods, capacity, explanation)
    return {
        "completion_dates": {
            str(class_id): day.isoformat() for class_id, day in sorted(completion_dates.items())
        },
        "latest_completion_date": latest_iso,
        "preferred_end_date": preferred.isoformat(),
        "hard_end_date": snapshot.hard_end_date.isoformat(),
        "margin_days": margin_days,
        "excess_days": excess_days,
        "classes_after_preferred": after,
        "disruption_cost": disruption_cost,
        "changed_lessons": changed_lessons,
        "teacher_gap_minutes": 0,
        "class_gap_minutes": 0,
        "preference_cost_minutes": 0,
        "room_change_cost": 0,
        "stop_reason": evidence.stop_reason if evidence is not None else "NOT_MEASURED",
        "certified_stages": evidence.certified_stages if evidence is not None else 0,
        "evidence": evidence_to_dict(evidence),
        "priorities_followed": evidence is not None
        and evidence.objective_scope
        in {"CONSTRUCTIVE_PRIORITIES", "CONSTRUCTIVE_RECOVERY_PRIORITIES"},
        "result_code": OUTCOME_PARTIAL if partial else OUTCOME_COMPLETE,
        **partial,
        **_rule_outcomes(snapshot, candidate),
        "validation": {
            "validator_version": report.validator_version,
            "valid": report.valid,
            "total_credit_minutes": report.total_credit_minutes,
        },
    }


def _apply_quality(metrics: dict[str, Any], quality: InitialQualityMetrics) -> None:
    metrics["teacher_gap_minutes"] = quality.teacher_gap_minutes
    metrics["class_gap_minutes"] = quality.class_gap_minutes
    metrics["preference_cost_minutes"] = quality.preference_cost_minutes
    metrics["room_change_cost"] = quality.room_change_cost


def _apply_home_rooms(
    metrics: dict[str, Any], snapshot: PlanningSnapshot, candidate: CandidateSchedule
) -> None:
    metrics["home_room_misses"] = home_room_misses(snapshot, candidate)
    metrics["avoidable_room_changes"] = avoidable_room_changes(snapshot, candidate)


def _priority_summary(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    *,
    published: CandidateSchedule | None = None,
    changed_lessons: int = 0,
) -> dict[str, Any]:
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    class_count = (
        len(
            {
                class_id
                for lesson in candidate.lessons
                for class_id in assignments[lesson.assignment_id].class_ids
            }
        )
        or 1
    )

    def display_values(schedule: CandidateSchedule, *, changed: int = 0) -> dict[str, Any]:
        measured = measure_priority_metrics(
            snapshot,
            schedule,
            changed_lessons=changed,
        )
        return {
            key: (
                (None if value is None else value.isoformat())
                if key == "finish_early"
                else value / class_count
                if key == "subject_pace"
                else value
            )
            for key, value in measured.items()
        }

    return {
        "proposal": display_values(candidate, changed=changed_lessons),
        "published": display_values(published) if published is not None else None,
    }


def _warnings(metrics: Mapping[str, Any]) -> list[str]:
    warnings = []
    if metrics.get("excess_days", 0) > 0:
        warnings.append(WARNING_AFTER_PREFERENCE)
    if metrics.get("stop_reason") == "SAFETY_LIMIT":
        warnings.append(WARNING_SEARCH_INTERRUPTED)
    return warnings


def initial_proposal_payload(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    *,
    quality: InitialQualityMetrics,
    report: ValidationReport,
    evidence: SearchEvidence | None,
    recovery_status: str = "NOT_ASSESSED",
    recovery_message: str = "",
    diagnoses: tuple[Diagnosis, ...] = (),
    extra_lessons: tuple[ScheduleException, ...] = (),
    periods: tuple[Period, ...] | None = None,
    capacity: CapacityCheck | None = None,
    explanation: UnplacedExplanation | None = None,
    published_groups: Sequence[GroupLesson] = (),
) -> ProposalPayload:
    metrics = _base_metrics(
        snapshot,
        report,
        evidence,
        disruption_cost=0,
        changed_lessons=0,
        candidate=candidate,
        periods=periods,
        capacity=capacity,
        explanation=explanation,
    )
    _apply_quality(metrics, quality)
    _apply_home_rooms(metrics, snapshot, candidate)
    metrics["priority_summary"] = _priority_summary(snapshot, candidate)
    metrics["recovery_assessment"] = {
        "status": recovery_status,
        "message": recovery_message,
    }
    metrics["diagnostics"] = diagnostics_summary(diagnoses)
    metrics["warnings"] = _warnings(metrics)
    metrics["exceptions"] += [_exception_row(row) for row in extra_lessons]
    return ProposalPayload(metrics=metrics, diff=build_diff(snapshot, candidate, published_groups))


def recovery_proposal_payload(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    *,
    quality: RecoveryQualityMetrics,
    report: ValidationReport,
    evidence: SearchEvidence | None,
    diagnoses: tuple[Diagnosis, ...] = (),
    warnings: tuple[str, ...] = (),
    extra_lessons: tuple[ScheduleException, ...] = (),
    periods: tuple[Period, ...] | None = None,
    capacity: CapacityCheck | None = None,
    explanation: UnplacedExplanation | None = None,
    published_groups: Sequence[GroupLesson] = (),
) -> ProposalPayload:
    # The search sees a moved lesson as already in place; the approver does not.
    changed = {row.source_lesson_id for row in quality.disruption.changes}
    changed_lessons = len(quality.disruption.changes) + len(
        snapshot.relocated_from.keys() - changed
    )
    metrics = _base_metrics(
        snapshot,
        report,
        evidence,
        disruption_cost=quality.disruption.total_cost,
        changed_lessons=changed_lessons,
        candidate=candidate,
        periods=periods,
        capacity=capacity,
        explanation=explanation,
    )
    _apply_quality(metrics, quality.initial)
    _apply_home_rooms(metrics, snapshot, candidate)
    published = CandidateSchedule(_published(snapshot)) if snapshot.baseline_lessons else None
    metrics["priority_summary"] = _priority_summary(
        snapshot,
        candidate,
        published=published,
        changed_lessons=changed_lessons,
    )
    metrics["diagnostics"] = diagnostics_summary(diagnoses)
    metrics["warnings"] = [*_warnings(metrics), *warnings]
    metrics["exceptions"] += [_exception_row(row) for row in extra_lessons]
    return ProposalPayload(metrics=metrics, diff=build_diff(snapshot, candidate, published_groups))
