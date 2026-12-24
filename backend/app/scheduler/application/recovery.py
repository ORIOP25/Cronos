"""Coordinate an AdaptiveRecovery over a snapshot with a published baseline.

The application owns the safety budget and the diagnosis. The concrete search
belongs to the composition root. A complete candidate is always revalidated by
the independent validator and its adaptive metrics are recalculated outside the
solver. An interrupted search never becomes an impossibility claim, and a
baseline invalidated by new data is reported instead of being kept.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from time import monotonic

from app.scheduler.application.contracts import (
    AdaptiveSearch,
    RepairSummary,
)
from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import (
    CandidateSchedule,
    PlanningSnapshot,
    SchedulingStrategy,
)
from app.scheduler.domain.candidate_validation import ValidationReport, validate_candidate
from app.scheduler.domain.capacity import aggregate_capacity_check, residual_minutes
from app.scheduler.domain.diagnostics import (
    Diagnosis,
    UnplacedExplanation,
    diagnose_baseline_stale,
    diagnose_capacity,
    diagnose_failure,
    diagnose_impossible_teacher_presence,
    diagnose_inactive_teachers,
    diagnose_inconclusive,
    diagnose_invalid_input,
    diagnose_partial,
    diagnose_protected_availability,
    diagnose_scope_proof,
    diagnose_teacher_presence_rules,
    explain_unplaced,
    places_no_new_lesson,
)
from app.scheduler.domain.quality import SearchEvidence
from app.scheduler.domain.recovery import (
    BaselineAssessment,
    RecoveryPolicy,
    RecoveryQualityMetrics,
    assess_baseline,
    measure_recovery_quality,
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
from app.scheduler.domain.stop import (
    BudgetPhase,
    ExecutionBudget,
    ExplorationPolicy,
)


@dataclass(frozen=True)
class RepairResult:
    outcome: str
    candidate: CandidateSchedule | None
    report: ValidationReport | None = None
    message: str = ""
    quality: RecoveryQualityMetrics | None = None
    evidence: SearchEvidence | None = None
    baseline: BaselineAssessment | None = None
    summary: RepairSummary | None = None
    diagnoses: tuple[Diagnosis, ...] = ()
    budget: ExecutionBudget | None = None
    wall_time_seconds: float = 0.0
    search_seconds: float = 0.0
    statistics: Mapping[str, int] = field(default_factory=dict)
    # Why hours of a partial candidate were not placed, for the proposal payload.
    explanation: UnplacedExplanation | None = field(default=None, repr=False, compare=False)

    @property
    def within_budget(self) -> bool:
        return self.budget is None or self.budget.within_budget


def _with_presence_hint(
    snapshot: PlanningSnapshot, diagnoses: tuple[Diagnosis, ...]
) -> tuple[Diagnosis, ...]:
    """Append the teacher-presence hint to a no-schedule terminal outcome (D09)."""
    hint = diagnose_teacher_presence_rules(snapshot)
    return diagnoses if hint is None else (*diagnoses, hint)


def _summary(snapshot: PlanningSnapshot, quality: RecoveryQualityMetrics) -> RepairSummary:
    completion_dates = dict(quality.initial.completion_dates)
    if not completion_dates:
        return RepairSummary(
            completion_dates={},
            latest_completion_date=None,
            preferred_end_date=snapshot.preferred_end_date,
            hard_end_date=snapshot.hard_end_date,
            classes_after_preferred=(),
            excess_days=0,
            disruption_cost=quality.disruption.total_cost,
            changed_lessons=len(quality.disruption.changes),
            incomplete_class_ids=quality.initial.incomplete_class_ids,
        )
    latest = max(completion_dates.values())
    return RepairSummary(
        completion_dates=completion_dates,
        latest_completion_date=latest,
        preferred_end_date=snapshot.preferred_end_date,
        hard_end_date=snapshot.hard_end_date,
        classes_after_preferred=tuple(
            sorted(
                class_id
                for class_id, day in completion_dates.items()
                if day > snapshot.preferred_end_date
            )
        ),
        excess_days=max(0, (latest - snapshot.preferred_end_date).days),
        disruption_cost=quality.disruption.total_cost,
        changed_lessons=len(quality.disruption.changes),
        incomplete_class_ids=quality.initial.incomplete_class_ids,
    )


def repair_schedule(
    snapshot: PlanningSnapshot,
    periods: tuple[Period, ...],
    baseline: CandidateSchedule,
    *,
    search: AdaptiveSearch,
    policy: RecoveryPolicy,
    prior_changes: frozenset[int] = frozenset(),
    exploration: ExplorationPolicy | None = None,
    should_cancel: Callable[[], bool] | None = None,
    trajectory_out: list | None = None,
    time_limit_seconds: float = 10.0,
    num_workers: int = 1,
    random_seed: int = 1,
    stop_at_first_complete: bool = False,
    allow_partial: bool = False,
) -> RepairResult:
    """Produce a complete, independently validated repair or an honest outcome."""
    if type(snapshot) is not PlanningSnapshot:
        raise ValueError("Repair needs a planning snapshot.")
    if snapshot.strategy is not SchedulingStrategy.ADAPTIVE_RECOVERY:
        raise ValueError("Repair needs an ADAPTIVE_RECOVERY snapshot.")
    if type(baseline) is not CandidateSchedule:
        raise ValueError("Repair needs the published baseline candidate.")
    if type(policy) is not RecoveryPolicy:
        raise ValueError("Repair needs an explicit recovery policy.")
    started = monotonic()
    mark = started
    budget = ExecutionBudget(limit_seconds=time_limit_seconds)

    def charge(phase: BudgetPhase) -> None:
        nonlocal mark
        now = monotonic()
        budget.charge(phase, now - mark)
        mark = now

    baseline_assessment = assess_baseline(snapshot, baseline.lessons)
    for assignment in snapshot.assignments:
        if residual_minutes(snapshot, assignment.assignment_id) < 0:
            charge(BudgetPhase.CONSTRUCTION)
            return RepairResult(
                OUTCOME_INVALID_INPUT,
                None,
                message="Executed or protected credit exceeds an assignment requirement.",
                baseline=baseline_assessment,
                diagnoses=(diagnose_invalid_input("Recorded progress exceeds the demand."),),
                budget=budget,
                wall_time_seconds=monotonic() - started,
            )
    protected_conflicts = diagnose_protected_availability(snapshot)
    if protected_conflicts:
        charge(BudgetPhase.CONSTRUCTION)
        return RepairResult(
            OUTCOME_INFEASIBLE,
            None,
            message="Hard availability conflicts with protected published lessons.",
            baseline=baseline_assessment,
            diagnoses=_with_presence_hint(snapshot, protected_conflicts),
            budget=budget,
            wall_time_seconds=monotonic() - started,
        )
    presence_conflict = diagnose_impossible_teacher_presence(snapshot, periods)
    if presence_conflict is not None:
        charge(BudgetPhase.CONSTRUCTION)
        return RepairResult(
            OUTCOME_INFEASIBLE,
            None,
            message=presence_conflict.message,
            baseline=baseline_assessment,
            diagnoses=_with_presence_hint(snapshot, (presence_conflict,)),
            budget=budget,
            wall_time_seconds=monotonic() - started,
        )
    capacity = aggregate_capacity_check(snapshot, periods)
    charge(BudgetPhase.CONSTRUCTION)
    skip_complete_search = False
    if capacity.proven_infeasible:
        if not allow_partial:
            return RepairResult(
                OUTCOME_INFEASIBLE,
                None,
                message="A repair cannot cover the demand with the current capacity.",
                baseline=baseline_assessment,
                diagnoses=_with_presence_hint(
                    snapshot, diagnose_capacity(snapshot, capacity, periods)
                ),
                budget=budget,
                wall_time_seconds=monotonic() - started,
            )
        skip_complete_search = True
    if budget.remaining_seconds <= 0:
        budget.omit("SEARCH")
        return RepairResult(
            OUTCOME_INCONCLUSIVE,
            None,
            message="The time limit was consumed before the search.",
            baseline=baseline_assessment,
            diagnoses=_with_presence_hint(
                snapshot, (diagnose_inconclusive("The time limit was consumed before the search."),)
            ),
            budget=budget,
            wall_time_seconds=monotonic() - started,
        )
    search_kwargs: dict[str, object] = {}
    if stop_at_first_complete:
        search_kwargs["stop_at_first_complete"] = True
    if allow_partial:
        search_kwargs["allow_partial"] = True
        if skip_complete_search:
            search_kwargs["skip_complete_search"] = True
    outcome: SearchOutcome = search(
        snapshot,
        periods,
        baseline,
        policy,
        prior_changes=prior_changes,
        time_limit_seconds=budget.remaining_seconds,
        num_workers=num_workers,
        random_seed=random_seed,
        exploration=exploration,
        should_cancel=should_cancel,
        trajectory_out=trajectory_out,
        **search_kwargs,
    )
    charge(BudgetPhase.SEARCH)
    search_seconds = outcome.wall_time_seconds
    if should_cancel is not None and should_cancel():
        return RepairResult(
            OUTCOME_CANCELLED,
            None,
            message="The request was cancelled before finalization.",
            baseline=baseline_assessment,
            evidence=outcome.evidence,
            budget=budget,
            wall_time_seconds=monotonic() - started,
            search_seconds=search_seconds,
            statistics=dict(outcome.statistics),
        )
    if outcome.status == OUTCOME_CANCELLED:
        return RepairResult(
            OUTCOME_CANCELLED,
            None,
            message=outcome.message or "The request was cancelled.",
            baseline=baseline_assessment,
            evidence=outcome.evidence,
            budget=budget,
            wall_time_seconds=monotonic() - started,
            search_seconds=search_seconds,
            statistics=dict(outcome.statistics),
        )
    if outcome.status in (OUTCOME_COMPLETE, OUTCOME_PARTIAL) and outcome.candidate is not None:
        report = validate_candidate(snapshot, outcome.candidate)
        if not report.valid:
            return RepairResult(
                OUTCOME_FAILED,
                None,
                report=report,
                message="The solver produced a candidate rejected by the validator.",
                baseline=baseline_assessment,
                evidence=outcome.evidence,
                diagnoses=_with_presence_hint(
                    snapshot, (diagnose_failure("The repair candidate failed validation."),)
                ),
                budget=budget,
                wall_time_seconds=monotonic() - started,
                search_seconds=search_seconds,
                statistics=dict(outcome.statistics),
            )
        if places_no_new_lesson(snapshot, outcome.candidate):
            diagnoses = (
                *diagnose_capacity(snapshot, capacity, periods),
                *diagnose_inactive_teachers(snapshot),
            )
            if not diagnoses:
                diagnoses = (
                    diagnose_scope_proof("No lesson could be placed for residual demand."),
                )
            return RepairResult(
                OUTCOME_INFEASIBLE,
                None,
                message="No lesson could be placed for the residual demand.",
                baseline=baseline_assessment,
                evidence=outcome.evidence,
                diagnoses=_with_presence_hint(snapshot, diagnoses),
                budget=budget,
                wall_time_seconds=monotonic() - started,
                search_seconds=search_seconds,
                statistics=dict(outcome.statistics),
            )
        final_status = OUTCOME_PARTIAL if outcome.candidate.unplaced else OUTCOME_COMPLETE
        quality = measure_recovery_quality(
            snapshot,
            baseline,
            outcome.candidate,
            policy,
            prior_changes=prior_changes,
        )
        summary = _summary(snapshot, quality)
        charge(BudgetPhase.FINALIZATION)
        if should_cancel is not None and should_cancel():
            return RepairResult(
                OUTCOME_CANCELLED,
                None,
                message="The request was cancelled during finalization.",
                baseline=baseline_assessment,
                evidence=outcome.evidence,
                budget=budget,
                wall_time_seconds=monotonic() - started,
                search_seconds=search_seconds,
                statistics=dict(outcome.statistics),
            )
        message = outcome.message
        diagnoses_list: list[Diagnosis] = []
        if not budget.within_budget:
            budget.omit("CERTIFICATION")
            message = (
                f"The search returned a {final_status.lower()} candidate, but the execution "
                f"exceeded its {budget.limit_seconds:.1f}s safety budget. {message}"
            )
        if baseline_assessment.requires_repair:
            diagnoses_list.append(
                diagnose_baseline_stale(
                    baseline_assessment.missing_minutes, baseline_assessment.excess_minutes
                )
            )
        explanation = None
        if final_status == OUTCOME_PARTIAL:
            explanation = explain_unplaced(snapshot, outcome.candidate, periods, capacity=capacity)
            diagnoses_list.extend(
                diagnose_partial(snapshot, outcome.candidate, periods, explanation=explanation)
            )
        return RepairResult(
            final_status,
            outcome.candidate,
            report=report,
            message=message,
            quality=quality,
            evidence=outcome.evidence,
            baseline=baseline_assessment,
            summary=summary,
            diagnoses=tuple(diagnoses_list),
            budget=budget,
            wall_time_seconds=monotonic() - started,
            search_seconds=search_seconds,
            statistics=dict(outcome.statistics),
            explanation=explanation,
        )
    if outcome.status == OUTCOME_INFEASIBLE:
        diagnoses = (
            *diagnose_capacity(snapshot, capacity, periods),
            *diagnose_inactive_teachers(snapshot),
        )
        if not diagnoses:
            diagnoses = (diagnose_scope_proof(outcome.message),)
        return RepairResult(
            OUTCOME_INFEASIBLE,
            None,
            message=outcome.message,
            baseline=baseline_assessment,
            evidence=outcome.evidence,
            diagnoses=_with_presence_hint(snapshot, diagnoses),
            budget=budget,
            wall_time_seconds=monotonic() - started,
            search_seconds=search_seconds,
            statistics=dict(outcome.statistics),
        )
    if outcome.status == OUTCOME_FAILED:
        diagnoses = (diagnose_failure(outcome.message or "The repair failed."),)
        message = outcome.message or "The repair failed."
    else:
        diagnoses = (diagnose_inconclusive(outcome.message or "The search stopped."),)
        message = outcome.message
    return RepairResult(
        outcome.status,
        None,
        message=message,
        baseline=baseline_assessment,
        evidence=outcome.evidence,
        diagnoses=_with_presence_hint(snapshot, diagnoses),
        budget=budget,
        wall_time_seconds=monotonic() - started,
        search_seconds=search_seconds,
        statistics=dict(outcome.statistics),
    )
