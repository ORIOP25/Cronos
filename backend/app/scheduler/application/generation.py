"""Coordinate an authorized CompleteGeneration over a snapshot.

The application depends only on the domain and on the injected search
operation; the concrete CP-SAT search belongs to the composition root.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from time import monotonic

from app.scheduler.application.contracts import (
    DEMONSTRATED,
    IMPOSSIBLE_PROVEN,
    INCONCLUSIVE,
    NOT_ASSESSED,
    CompletionReport,
    RecoveryAssessment,
    ScheduleSearch,
)
from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import (
    CandidateSchedule,
    PlanningSnapshot,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import (
    ValidationReport,
    ValidationViolationCode,
    validate_candidate,
)
from app.scheduler.domain.capacity import aggregate_capacity_check, residual_minutes
from app.scheduler.domain.diagnostics import (
    Diagnosis,
    UnplacedExplanation,
    diagnose_capacity,
    diagnose_impossible_teacher_presence,
    diagnose_inactive_teachers,
    diagnose_joint_isolation,
    diagnose_partial,
    diagnose_teacher_presence_rules,
    explain_unplaced,
    places_no_new_lesson,
)
from app.scheduler.domain.quality import (
    InitialQualityMetrics,
    SearchEvidence,
    measure_initial_quality,
)
from app.scheduler.domain.results import (
    OUTCOME_CANCELLED,
    OUTCOME_COMPLETE,
    OUTCOME_FAILED,
    OUTCOME_INCONCLUSIVE,
    OUTCOME_INFEASIBLE,
    OUTCOME_INVALID_INPUT,
    OUTCOME_PARTIAL,
    SearchOutcome,
)

RECOVERY_SCENARIO = "CANCEL_LATEST_PLANNED_LESSON"


def _with_presence_hint(
    snapshot: PlanningSnapshot, diagnoses: tuple[Diagnosis, ...]
) -> tuple[Diagnosis, ...]:
    """Append the teacher-presence hint to a no-schedule terminal outcome (D09)."""
    hint = diagnose_teacher_presence_rules(snapshot)
    return diagnoses if hint is None else (*diagnoses, hint)


@dataclass(frozen=True)
class GenerationResult:
    outcome: str
    candidate: CandidateSchedule | None
    report: ValidationReport | None = None
    message: str = ""
    objective_days: int | None = None
    wall_time_seconds: float = 0.0
    search_seconds: float = 0.0
    quality: InitialQualityMetrics | None = None
    evidence: SearchEvidence | None = None
    completion: CompletionReport | None = None
    diagnoses: tuple[Diagnosis, ...] = ()
    statistics: Mapping[str, int] = field(default_factory=dict)
    # Why hours of a partial candidate were not placed, for the proposal payload.
    explanation: UnplacedExplanation | None = field(default=None, repr=False, compare=False)


def _completion_report(
    snapshot: PlanningSnapshot,
    quality: InitialQualityMetrics,
    recovery: RecoveryAssessment,
) -> CompletionReport:
    completion_dates = dict(quality.completion_dates)
    if not completion_dates:
        return CompletionReport(
            completion_dates={},
            latest_completion_date=None,
            preferred_end_date=snapshot.preferred_end_date,
            margin_days=None,
            classes_after_preferred=(),
            recovery=recovery,
            incomplete_class_ids=quality.incomplete_class_ids,
            hard_end_date=snapshot.hard_end_date,
        )
    latest = max(completion_dates.values())
    return CompletionReport(
        completion_dates=completion_dates,
        latest_completion_date=latest,
        preferred_end_date=snapshot.preferred_end_date,
        margin_days=(snapshot.preferred_end_date - latest).days,
        classes_after_preferred=tuple(
            sorted(
                class_id
                for class_id, day in completion_dates.items()
                if day > snapshot.preferred_end_date
            )
        ),
        recovery=recovery,
        incomplete_class_ids=quality.incomplete_class_ids,
        hard_end_date=snapshot.hard_end_date,
    )


def recovery_assessment(
    snapshot: PlanningSnapshot,
    periods: tuple[Period, ...],
    candidate: CandidateSchedule,
    *,
    search: ScheduleSearch,
    time_limit_seconds: float = 10.0,
    num_workers: int = 1,
    random_seed: int = 1,
) -> RecoveryAssessment:
    """Remove the latest planned lesson and test recomposition for that scenario."""
    protected_ids = {lesson.lesson_id for lesson in snapshot.protected_lessons}
    planned = [lesson for lesson in candidate.lessons if lesson.lesson_id not in protected_ids]
    if not planned:
        return RecoveryAssessment(RECOVERY_SCENARIO, NOT_ASSESSED, "No planned lesson exists.")
    target = max(planned, key=lambda lesson: lesson.period.start_utc)
    assignment = snapshot.assignment_for(target.assignment_id)
    if assignment is None:
        return RecoveryAssessment(RECOVERY_SCENARIO, NOT_ASSESSED, "Unknown assignment.")
    perturbed = replace(
        snapshot,
        unavailable=(
            *snapshot.unavailable,
            *(
                Unavailability.physical(UnavailableResource.CLASS, class_id, target.period)
                for class_id in assignment.class_ids
            ),
            Unavailability.physical(
                UnavailableResource.TEACHER, assignment.teacher_id, target.period
            ),
        ),
    )
    outcome = search(
        perturbed,
        periods,
        time_limit_seconds=time_limit_seconds,
        num_workers=num_workers,
        random_seed=random_seed,
    )
    if outcome.status == OUTCOME_COMPLETE:
        return RecoveryAssessment(
            RECOVERY_SCENARIO,
            DEMONSTRATED,
            "A complete schedule exists after cancelling that lesson.",
        )
    if outcome.status == OUTCOME_INFEASIBLE:
        return RecoveryAssessment(
            RECOVERY_SCENARIO,
            IMPOSSIBLE_PROVEN,
            "No complete schedule exists after cancelling that lesson.",
        )
    return RecoveryAssessment(RECOVERY_SCENARIO, INCONCLUSIVE, outcome.message)


def generate_complete(
    snapshot: PlanningSnapshot,
    periods: tuple[Period, ...],
    *,
    search: ScheduleSearch,
    assess_recovery: bool = False,
    should_cancel: Callable[[], bool] | None = None,
    recovery_time_limit_seconds: float | None = None,
    time_limit_seconds: float = 10.0,
    num_workers: int = 1,
    random_seed: int = 1,
    stop_at_first_complete: bool = False,
    allow_partial: bool = False,
) -> GenerationResult:
    """Produce a complete, independently validated schedule or an honest outcome."""
    if type(snapshot) is not PlanningSnapshot:
        raise ValueError("Generation needs a planning snapshot.")
    started = monotonic()
    for assignment in snapshot.assignments:
        if residual_minutes(snapshot, assignment.assignment_id) < 0:
            return GenerationResult(
                OUTCOME_INVALID_INPUT,
                None,
                message="Executed or protected credit exceeds an assignment requirement.",
            )
    presence_conflict = diagnose_impossible_teacher_presence(snapshot, periods)
    if presence_conflict is not None:
        return GenerationResult(
            OUTCOME_INFEASIBLE,
            None,
            message=presence_conflict.message,
            diagnoses=_with_presence_hint(snapshot, (presence_conflict,)),
            wall_time_seconds=monotonic() - started,
        )
    capacity = aggregate_capacity_check(snapshot, periods)
    skip_complete_search = False
    if capacity.proven_infeasible:
        if not allow_partial:
            isolation = diagnose_joint_isolation(snapshot, periods)
            if isolation is not None:
                return GenerationResult(
                    OUTCOME_INFEASIBLE,
                    None,
                    message=isolation.message,
                    evidence=SearchEvidence(
                        objective_scope="JOINT_UNIT_CAPACITY",
                        stages=(),
                        certified_stages=0,
                        stop_reason=isolation.code.value,
                    ),
                    diagnoses=_with_presence_hint(snapshot, (isolation,)),
                    wall_time_seconds=monotonic() - started,
                )
            details = ", ".join(
                [
                    f"assignment {assignment_id}: {minutes} minute(s)"
                    for assignment_id, minutes in sorted(capacity.deficits.items())
                ]
                + [
                    f"class {class_id}: {minutes} minute(s)"
                    for class_id, minutes in sorted(capacity.class_deficits.items())
                ]
                + [
                    f"teacher {teacher_id}: {minutes} minute(s)"
                    for teacher_id, minutes in sorted(capacity.teacher_deficits.items())
                ]
            )
            return GenerationResult(
                OUTCOME_INFEASIBLE,
                None,
                message=f"Proven minimum deficit: {details}.",
                diagnoses=_with_presence_hint(
                    snapshot, diagnose_capacity(snapshot, capacity, periods)
                ),
            )
        skip_complete_search = True
    remaining_seconds = time_limit_seconds - (monotonic() - started)
    if remaining_seconds <= 0:
        return GenerationResult(
            OUTCOME_INCONCLUSIVE,
            None,
            message="The time limit was consumed before the search.",
            diagnoses=_with_presence_hint(snapshot, ()),
            wall_time_seconds=monotonic() - started,
        )
    search_kwargs: dict[str, object] = {}
    if allow_partial:
        search_kwargs["allow_partial"] = True
        if skip_complete_search:
            search_kwargs["skip_complete_search"] = True
    outcome: SearchOutcome = search(
        snapshot,
        periods,
        time_limit_seconds=remaining_seconds,
        num_workers=num_workers,
        random_seed=random_seed,
        should_cancel=should_cancel,
        stop_at_first_complete=stop_at_first_complete,
        **search_kwargs,
    )
    search_seconds = outcome.wall_time_seconds
    if should_cancel is not None and should_cancel():
        return GenerationResult(
            OUTCOME_CANCELLED,
            None,
            message="The request was cancelled before finalization.",
            wall_time_seconds=monotonic() - started,
            search_seconds=search_seconds,
            evidence=outcome.evidence,
            statistics=dict(outcome.statistics),
        )
    if outcome.status == OUTCOME_CANCELLED:
        return GenerationResult(
            OUTCOME_CANCELLED,
            None,
            message=outcome.message or "The request was cancelled.",
            wall_time_seconds=monotonic() - started,
            search_seconds=search_seconds,
            evidence=outcome.evidence,
            statistics=dict(outcome.statistics),
        )
    if outcome.status in (OUTCOME_COMPLETE, OUTCOME_PARTIAL) and outcome.candidate is not None:
        report = validate_candidate(snapshot, outcome.candidate)
        if not report.valid:
            message = "The solver produced a candidate rejected by the validator."
            if any(
                violation.code is ValidationViolationCode.LUNCH_BREAK_VIOLATION
                for violation in report.violations
            ):
                message = (
                    "The candidate cannot satisfy the mandatory lunch break with the "
                    "protected lessons and available resources."
                )
            return GenerationResult(
                OUTCOME_FAILED,
                None,
                report=report,
                message=message,
                diagnoses=_with_presence_hint(snapshot, ()),
                wall_time_seconds=monotonic() - started,
                search_seconds=search_seconds,
                evidence=outcome.evidence,
            )
        if places_no_new_lesson(snapshot, outcome.candidate):
            diagnoses = (
                diagnose_capacity(snapshot, capacity, periods) if capacity.proven_infeasible else ()
            )
            return GenerationResult(
                OUTCOME_INFEASIBLE,
                None,
                message="No lesson could be placed for the residual demand.",
                diagnoses=_with_presence_hint(
                    snapshot, (*diagnoses, *diagnose_inactive_teachers(snapshot))
                ),
                wall_time_seconds=monotonic() - started,
                search_seconds=search_seconds,
                evidence=outcome.evidence,
                statistics=dict(outcome.statistics),
            )
        final_status = OUTCOME_PARTIAL if outcome.candidate.unplaced else OUTCOME_COMPLETE
        quality = measure_initial_quality(snapshot, outcome.candidate)
        recovery_budget = time_limit_seconds - (monotonic() - started)
        if recovery_time_limit_seconds is not None:
            recovery_budget = min(recovery_budget, recovery_time_limit_seconds)
        if (
            final_status == OUTCOME_COMPLETE
            and assess_recovery
            and not stop_at_first_complete
            and recovery_budget > 0
        ):
            recovery = recovery_assessment(
                snapshot,
                periods,
                outcome.candidate,
                search=search,
                time_limit_seconds=recovery_budget,
                num_workers=num_workers,
                random_seed=random_seed,
            )
        else:
            recovery = RecoveryAssessment(RECOVERY_SCENARIO, NOT_ASSESSED, "Not tested.")
        explanation, diagnoses = None, ()
        if final_status == OUTCOME_PARTIAL:
            explanation = explain_unplaced(snapshot, outcome.candidate, periods, capacity=capacity)
            diagnoses = diagnose_partial(
                snapshot, outcome.candidate, periods, explanation=explanation
            )
        return GenerationResult(
            final_status,
            outcome.candidate,
            report=report,
            objective_days=outcome.objective_days,
            wall_time_seconds=monotonic() - started,
            search_seconds=search_seconds,
            quality=quality,
            diagnoses=diagnoses,
            statistics=dict(outcome.statistics),
            evidence=outcome.evidence,
            completion=_completion_report(snapshot, quality, recovery),
            explanation=explanation,
        )
    if outcome.status == OUTCOME_INFEASIBLE:
        base_diagnoses = (
            diagnose_capacity(snapshot, capacity, periods) if capacity.proven_infeasible else ()
        )
        return GenerationResult(
            OUTCOME_INFEASIBLE,
            None,
            message=outcome.message,
            diagnoses=_with_presence_hint(
                snapshot, (*base_diagnoses, *diagnose_inactive_teachers(snapshot))
            ),
            wall_time_seconds=monotonic() - started,
            search_seconds=search_seconds,
            evidence=outcome.evidence,
            statistics=dict(outcome.statistics),
        )
    return GenerationResult(
        outcome.status,
        None,
        message=outcome.message,
        diagnoses=_with_presence_hint(snapshot, ()),
        wall_time_seconds=monotonic() - started,
        search_seconds=search_seconds,
        evidence=outcome.evidence,
        statistics=dict(outcome.statistics),
    )
