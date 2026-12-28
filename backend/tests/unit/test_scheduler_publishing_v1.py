"""W09.3/R89: the proposal diff separates changes and recurs debt planning."""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest

from app.scheduler.application.publishing import (
    build_diff,
    diagnostics_summary,
    initial_proposal_payload,
    plan_recovery_allocations,
    recovery_proposal_payload,
)
from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    GridSlot,
    HomeRoom,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
)
from app.scheduler.domain.candidate_validation import ValidationReport
from app.scheduler.domain.capacity import debt_after_substitutions, unreservable_debt_assignments
from app.scheduler.domain.debt import RecoveryAllocation
from app.scheduler.domain.diagnostics import Diagnosis, DiagnosisCode, EvidenceKind
from app.scheduler.domain.priorities import CRITERION_KEYS, UNIT_COSTS, PriorityWeights
from app.scheduler.domain.priority_metrics import measure_priority_metrics, priority_cost
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice, UnplacedModule
from app.scheduler.domain.quality import InitialQualityMetrics
from app.scheduler.domain.recovery import DisruptionMetrics, RecoveryQualityMetrics
from app.scheduler.domain.rule_primitives import GroupLesson, SchoolRuleSet
from app.scheduler.domain.rule_shortfalls import ScheduleException

GRID = (GridSlot(0, time(9, 0), time(9, 50)), GridSlot(1, time(9, 0), time(9, 50)))
ASSIGNMENT = Assignment(
    assignment_id=1,
    class_ids=(1,),
    subject_id=1,
    teacher_id=1,
    eligible_room_ids=frozenset({1}),
    modules=(ModuleRequirement(1, 1, 200),),
)


def _lesson(lesson_id, day, offset=0):
    return ScheduledLesson(
        lesson_id=lesson_id,
        assignment_id=1,
        period=normalize_period(day, time(9, 0), time(9, 50), "Europe/Lisbon"),
        room_id=1,
        credit_minutes=50,
        slices=(ModuleSlice(lesson_id, 1, offset, 50),),
    )


def _snapshot(baseline):
    return PlanningSnapshot(
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        origin=date(2026, 9, 1),
        preferred_end_date=date(2026, 9, 30),
        hard_end_date=date(2026, 10, 31),
        timezone_name="Europe/Lisbon",
        grid_slots=GRID,
        assignments=(ASSIGNMENT,),
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=(),
        baseline_lessons=baseline,
    )


def test_a_moved_lesson_is_physical_and_an_insertion_is_counted():
    baseline = (_lesson(1, date(2026, 9, 7)),)
    candidate = CandidateSchedule(
        (_lesson(1, date(2026, 9, 8)), _lesson(2, date(2026, 9, 14), offset=50))
    )

    diff = build_diff(_snapshot(baseline), candidate)

    assert diff["is_first_generation"] is False
    assert diff["counts"] == {
        "added": 1,
        "removed": 0,
        "moved": 1,
        "room_changed": 0,
        "modular_updates": 0,
        "group_changes": 0,
    }
    assert diff["groups"] == []
    moved = next(row for row in diff["physical"] if row["change_type"] == "MOVED")
    assert moved["lesson_id"] == 1
    assert moved["before"]["date"] == "2026-09-07"
    assert moved["after"]["date"] == "2026-09-08"


def test_a_projection_change_at_the_same_position_is_modular_only():
    baseline = (_lesson(1, date(2026, 9, 7), offset=0),)
    candidate = CandidateSchedule((_lesson(1, date(2026, 9, 7), offset=50),))

    diff = build_diff(_snapshot(baseline), candidate)

    assert diff["physical"] == []
    assert diff["counts"]["modular_updates"] == 1
    assert diff["modular"][0]["before"] == [{"module_id": 1, "offset_minutes": 0, "minutes": 50}]
    assert diff["modular"][0]["after"] == [{"module_id": 1, "offset_minutes": 50, "minutes": 50}]


def test_a_first_generation_has_no_baseline_to_compare():
    candidate = CandidateSchedule((_lesson(1, date(2026, 9, 7)),))

    diff = build_diff(_snapshot(()), candidate)

    assert diff["is_first_generation"] is True
    assert diff["counts"]["added"] == 1
    assert diff["modular"] == []


def test_the_proposal_publishes_the_home_room_metrics_for_both_payloads():
    """❌ R21/T08: a proposta publica falhas de sala da turma e mudanças evitáveis."""
    day = date(2026, 9, 21)
    snapshot = replace(
        _snapshot(()),
        assignments=(replace(ASSIGNMENT, eligible_room_ids=frozenset({1, 2})),),
        home_rooms=(HomeRoom(class_id=1, room_id=2),),
    )
    first = ScheduledLesson(
        lesson_id=1,
        assignment_id=1,
        period=normalize_period(day, time(9, 0), time(9, 50), "Europe/Lisbon"),
        room_id=1,
        credit_minutes=50,
        slices=(ModuleSlice(1, 1, 0, 50),),
    )
    second = replace(
        first,
        lesson_id=2,
        period=normalize_period(day, time(10, 0), time(10, 50), "Europe/Lisbon"),
        room_id=2,
        slices=(ModuleSlice(2, 1, 50, 50),),
    )
    candidate = CandidateSchedule((first, second))
    quality = InitialQualityMetrics(
        completion_dates={1: day},
        teacher_gap_minutes=0,
        class_gap_minutes=0,
        preference_cost_minutes=0,
        room_change_cost=0,
    )
    report = ValidationReport(
        validator_version="test",
        violations=(),
        credited_minutes={},
        completion_dates={1: day},
        total_credit_minutes=0,
    )

    extra = ScheduleException(
        kind="EXTRA_LESSON", class_id=1, day=day, minutes=60, subject_name="Inglês"
    )
    initial = initial_proposal_payload(
        snapshot,
        candidate,
        quality=quality,
        report=report,
        evidence=None,
        extra_lessons=(extra,),
    )
    recovery = recovery_proposal_payload(
        snapshot,
        candidate,
        quality=RecoveryQualityMetrics(
            initial=quality, disruption=DisruptionMetrics(changes=(), total_cost=0)
        ),
        report=report,
        evidence=None,
    )

    # A new grid keeps the published lessons too, so its proposal also names an extra one.
    assert initial.metrics["exceptions"][-1]["kind"] == "EXTRA_LESSON"
    for payload in (initial, recovery):
        assert payload.metrics["home_room_misses"] == 1
        assert payload.metrics["avoidable_room_changes"] == 1


def test_priority_summary_contains_proposal_and_published_measurements():
    day = date(2026, 9, 21)
    candidate = CandidateSchedule((_lesson(1, day),))
    quality = InitialQualityMetrics(
        completion_dates={1: day},
        teacher_gap_minutes=0,
        class_gap_minutes=0,
        preference_cost_minutes=0,
        room_change_cost=0,
    )
    report = ValidationReport(
        validator_version="test",
        violations=(),
        credited_minutes={},
        completion_dates={1: day},
        total_credit_minutes=0,
    )

    initial = initial_proposal_payload(
        _snapshot(()), candidate, quality=quality, report=report, evidence=None
    )
    recovery = recovery_proposal_payload(
        _snapshot(candidate.lessons),
        candidate,
        quality=RecoveryQualityMetrics(
            initial=quality, disruption=DisruptionMetrics(changes=(), total_cost=0)
        ),
        report=report,
        evidence=None,
    )

    assert set(initial.metrics["priority_summary"]["proposal"]) == set(CRITERION_KEYS)
    assert initial.metrics["priority_summary"]["published"] is None
    assert set(recovery.metrics["priority_summary"]["proposal"]) == set(CRITERION_KEYS)
    assert set(recovery.metrics["priority_summary"]["published"]) == set(CRITERION_KEYS)


def test_subject_pace_summary_is_per_class_while_cost_uses_the_total():
    day_10 = date(2026, 9, 11)
    day_30 = date(2026, 10, 1)
    assignments = (
        ASSIGNMENT,
        replace(
            ASSIGNMENT,
            assignment_id=2,
            subject_id=2,
            modules=(ModuleRequirement(2, 1, 200),),
        ),
        replace(
            ASSIGNMENT,
            assignment_id=3,
            class_ids=(2,),
            subject_id=3,
            modules=(ModuleRequirement(3, 1, 200),),
        ),
    )
    candidate = CandidateSchedule(
        (
            _lesson(1, day_10),
            replace(_lesson(2, day_30), assignment_id=2),
            replace(_lesson(3, day_10), assignment_id=3),
        )
    )
    school = replace(_snapshot(()), assignments=assignments)
    quality = InitialQualityMetrics(
        completion_dates={1: day_30, 2: day_10},
        teacher_gap_minutes=0,
        class_gap_minutes=0,
        preference_cost_minutes=0,
        room_change_cost=0,
    )
    report = ValidationReport(
        validator_version="test",
        violations=(),
        credited_minutes={},
        completion_dates={1: day_30, 2: day_10},
        total_credit_minutes=0,
    )
    payload = initial_proposal_payload(
        school, candidate, quality=quality, report=report, evidence=None
    )
    levels = {key: 0 for key in CRITERION_KEYS}
    levels["subject_pace"] = 2
    measured = measure_priority_metrics(school, candidate)

    assert measured["subject_pace"] == 20
    assert payload.metrics["priority_summary"]["proposal"]["subject_pace"] == 10
    # Level 2 doubles the calibrated unit cost of the 20-day total (T13).
    assert (
        priority_cost(measured, PriorityWeights(levels), origin=school.origin, lesson_minutes=60)
        == 2 * UNIT_COSTS["subject_pace"] * 20
    )


def _credit_lesson(lesson_id, day, credit):
    return ScheduledLesson(
        lesson_id=lesson_id,
        assignment_id=1,
        period=normalize_period(day, time(9, 0), time(9, 50), "Europe/Lisbon"),
        room_id=1,
        credit_minutes=credit,
        slices=(ModuleSlice(lesson_id, 1, 0, credit),),
    )


def _adaptive_snapshot(debt, claims):
    return replace(
        _snapshot(()),
        active_version_id=1,
        open_debt_minutes=debt,
        claim_assignments=claims,
    )


def test_diagnostics_summary_keeps_the_affected_subject():
    diagnosis = Diagnosis(
        code=DiagnosisCode.INSUFFICIENT_INTERSECTION,
        evidence_kind=EvidenceKind.PROVEN_LOWER_BOUND,
        message="Missing minutes.",
        scope="ASSIGNMENT:1",
        minimum_missing_minutes=30,
        affected_class_ids=(2,),
        affected_subject_id=3,
    )

    assert diagnostics_summary((diagnosis,)) == [
        {
            "code": "INSUFFICIENT_INTERSECTION",
            "message": "Missing minutes.",
            "suggestions": [],
            "minimum_missing_minutes": 30,
            "affected_class_ids": [2],
            "affected_subject_id": 3,
            "affected_teacher_ids": [],
        }
    ]


def test_allocations_split_a_claim_across_lessons_in_chronological_order():
    snapshot = _adaptive_snapshot({7: 50}, {7: 1})
    candidate = CandidateSchedule(
        (_credit_lesson(1, date(2026, 9, 7), 30), _credit_lesson(2, date(2026, 9, 8), 40))
    )

    allocations = plan_recovery_allocations(snapshot, candidate)

    assert [(row.lesson_id, row.claim_id, row.minutes) for row in allocations] == [
        (1, 7, 30),
        (2, 7, 20),
    ]


def test_allocations_follow_the_claim_order_from_the_caller():
    snapshot = _adaptive_snapshot({1: 30, 2: 40}, {1: 1, 2: 1})
    candidate = CandidateSchedule(
        (_credit_lesson(1, date(2026, 9, 7), 50), _credit_lesson(2, date(2026, 9, 8), 50))
    )

    allocations = plan_recovery_allocations(snapshot, candidate, claim_order=[2, 1])

    assert allocations[0].claim_id == 2
    assert allocations[0].minutes == 40


def test_recovery_debt_is_reserved_only_after_the_stability_window():
    frozen = _credit_lesson(1, date(2026, 9, 7), 50)
    snapshot = replace(
        _adaptive_snapshot({7: 50}, {7: 1}),
        protected_dates=frozenset({frozen.period.school_date}),
        protected_lessons=(frozen,),
    )
    candidate = CandidateSchedule((frozen, _credit_lesson(2, date(2026, 9, 8), 50)))

    allocations = plan_recovery_allocations(snapshot, candidate)

    assert [(row.lesson_id, row.minutes) for row in allocations] == [(2, 50)]


def test_an_approved_recovery_that_enters_the_window_keeps_its_reservation():
    frozen = _credit_lesson(1, date(2026, 9, 7), 50)
    snapshot = replace(
        _adaptive_snapshot({7: 50, 8: 50}, {7: 1, 8: 1}),
        protected_dates=frozenset({frozen.period.school_date}),
        protected_lessons=(frozen,),
        reservations=(RecoveryAllocation(1, frozen.lesson_id, 7, 50),),
    )
    candidate = CandidateSchedule((frozen, _credit_lesson(2, date(2026, 9, 8), 50)))

    allocations = plan_recovery_allocations(snapshot, candidate, claim_order=[8, 7])

    assert [(row.claim_id, row.lesson_id, row.minutes) for row in allocations] == [
        (8, 2, 50),
        (7, 1, 50),
    ]


def test_allocations_never_exceed_a_lesson_credit():
    snapshot = _adaptive_snapshot({1: 40, 2: 10}, {1: 1, 2: 1})
    candidate = CandidateSchedule((_credit_lesson(1, date(2026, 9, 7), 50),))

    allocations = plan_recovery_allocations(snapshot, candidate)

    assert sum(row.minutes for row in allocations) == 50
    assert all(row.minutes <= 50 for row in allocations)
    assert [(row.claim_id, row.minutes) for row in allocations] == [(1, 40), (2, 10)]


def test_every_class_of_a_joint_unit_misses_the_hours_left_to_place():
    joint = replace(ASSIGNMENT, class_ids=(1, 2))
    snapshot = replace(
        _adaptive_snapshot({7: 100, 8: 100}, {7: 1, 8: 1}),
        assignments=(joint,),
        claim_classes={7: 1, 8: 2},
    )
    candidate = CandidateSchedule(
        (_credit_lesson(1, date(2026, 9, 7), 50),), unplaced=(UnplacedModule(1, 1, 50),)
    )

    allocations = plan_recovery_allocations(snapshot, candidate)

    assert [(row.claim_id, row.minutes) for row in allocations] == [(7, 50), (8, 50)]
    with pytest.raises(ValueError, match="exceeds the candidate credit"):
        plan_recovery_allocations(replace(snapshot, claim_classes={7: 1, 8: 1}), candidate)


def test_allocations_reject_open_debt_beyond_the_candidate_credit():
    snapshot = _adaptive_snapshot({1: 80}, {1: 1})
    candidate = CandidateSchedule((_credit_lesson(1, date(2026, 9, 7), 50),))

    with pytest.raises(ValueError, match="exceeds the candidate credit"):
        plan_recovery_allocations(snapshot, candidate)


def _protected_block():
    """Three consecutive protected 50-minute lessons: 150 minutes, 50 left as residual."""
    return tuple(
        replace(
            _credit_lesson(lesson_id, date(2026, 9, day), 50),
            slices=(ModuleSlice(lesson_id, 1, offset, 50),),
        )
        for lesson_id, day, offset in ((1, 7, 0), (2, 8, 50), (3, 9, 100))
    )


def _window_snapshot(debt, claims, protected, reservations=()):
    """Adaptive snapshot whose protected lessons already cover part of the unit."""
    return replace(
        _adaptive_snapshot(debt, claims),
        protected_dates=frozenset(lesson.period.school_date for lesson in protected),
        protected_lessons=protected,
        reservations=reservations,
    )


def test_debt_that_fits_the_unprotected_residual_is_reservable():
    snapshot = _window_snapshot({7: 50}, {7: 1}, _protected_block())

    assert unreservable_debt_assignments(snapshot) == ()


def test_debt_only_coverable_inside_the_window_is_unreservable():
    snapshot = _window_snapshot({7: 80}, {7: 1}, _protected_block())

    assert unreservable_debt_assignments(snapshot) == (1,)


def test_a_committed_reservation_inside_the_window_counts_as_capacity():
    snapshot = _window_snapshot(
        {7: 80}, {7: 1}, _protected_block(), reservations=(RecoveryAllocation(1, 1, 7, 30),)
    )

    assert unreservable_debt_assignments(snapshot) == ()


def test_planned_substitutions_pay_only_the_debt_that_no_lesson_can_recover():
    # 50 minutes of residual for 110 of debt: 60 too many, 20 of them held by the window.
    snapshot = _window_snapshot(
        {7: 60, 8: 50}, {7: 1, 8: 1}, _protected_block(), (RecoveryAllocation(1, 1, 7, 20),)
    )
    group = (1, ASSIGNMENT.class_ids[0])

    assert debt_after_substitutions(snapshot, {}, (7, 8)) == {7: 60, 8: 50}
    assert debt_after_substitutions(snapshot, {group: 30}, (7, 8)) == {7: 30, 8: 50}
    # The substitution will settle the oldest debt, which can have the higher id.
    assert debt_after_substitutions(snapshot, {group: 30}, (8, 7)) == {7: 60, 8: 20}
    # Never more than what is too many, and never the minutes that a lesson already holds.
    assert debt_after_substitutions(snapshot, {group: 90}, (7, 8)) == {7: 20, 8: 50}
    paid = replace(snapshot, open_debt_minutes={7: 20, 8: 50})
    assert unreservable_debt_assignments(paid) == ()


def test_open_debt_is_compared_per_class_of_a_joint_unit():
    joint = replace(ASSIGNMENT, class_ids=(1, 2))
    snapshot = replace(
        _window_snapshot({7: 30, 8: 30}, {7: 1, 8: 1}, _protected_block()),
        assignments=(joint,),
        claim_classes={7: 1, 8: 2},
    )

    assert unreservable_debt_assignments(snapshot) == ()
    assert unreservable_debt_assignments(replace(snapshot, claim_classes={7: 1, 8: 1})) == (1,)


def test_nothing_is_unreservable_without_a_published_version_or_open_debt():
    no_version = replace(
        _window_snapshot({7: 80}, {7: 1}, _protected_block()), active_version_id=None
    )

    assert unreservable_debt_assignments(no_version) == ()
    assert unreservable_debt_assignments(_snapshot(())) == ()


def _group(day, hour=9, room=1, group_id=7):
    period = normalize_period(day, time(hour), time(hour, 50), "Europe/Lisbon")
    return GroupLesson(group_id, 2, room, period, (1,))


def _group_diff(published, planned, **fields):
    rules = SchoolRuleSet.of((), group_lessons=planned)
    snapshot = replace(_snapshot(()), school_rules=rules, **fields)
    return build_diff(snapshot, CandidateSchedule(()), published)


def _changes(diff):
    return [
        (
            row["change_type"],
            row["group_id"],
            row["before"] and (row["before"]["date"], row["before"]["start"]),
            row["after"] and (row["after"]["date"], row["after"]["start"]),
        )
        for row in diff["groups"]
    ]


def test_group_lessons_are_compared_week_by_week():
    first, second, third = date(2026, 9, 7), date(2026, 9, 14), date(2026, 9, 21)
    published = (_group(first), _group(second), _group(third), _group(first, group_id=8))
    planned = (
        _group(first),  # unchanged
        _group(second + timedelta(days=1), room=3),  # moved, with another room
        _group(third, room=3),
        _group(third, hour=10),  # one more
    )

    diff = _group_diff(published, planned)

    assert _changes(diff) == [
        ("MOVED", 7, ("2026-09-14", "09:00"), ("2026-09-15", "09:00")),
        ("ROOM_CHANGED", 7, ("2026-09-21", "09:00"), ("2026-09-21", "09:00")),
        ("ADDED", 7, None, ("2026-09-21", "10:00")),
        ("REMOVED", 8, ("2026-09-07", "09:00"), None),
    ]
    assert diff["counts"]["group_changes"] == 4
    assert diff["counts"]["moved"] == diff["counts"]["removed"] == 0
    assert diff["groups"][0]["group_name"] is None
    assert diff["groups"][0]["after"] == {
        "date": "2026-09-15",
        "start": "09:00",
        "end": "09:50",
        "room_id": 3,
    }


def test_a_school_left_without_groups_shows_the_open_lessons_as_removed():
    given, frozen, open_ = date(2026, 9, 7), date(2026, 9, 14), date(2026, 9, 21)
    published = (_group(given), _group(frozen), _group(open_))

    diff = _group_diff(
        published,
        (),
        now_utc=datetime(2026, 9, 8, tzinfo=UTC),
        protected_dates=frozenset({frozen}),
    )

    assert _changes(diff) == [("REMOVED", 7, ("2026-09-21", "09:00"), None)]


def test_diff_prefers_source_lesson_id_over_the_lesson_identity():
    baseline = (_lesson(1, date(2026, 9, 7)), _lesson(2, date(2026, 9, 8), offset=50))
    candidate = CandidateSchedule(
        (replace(_lesson(1, date(2026, 9, 8), offset=50), source_lesson_id=2),)
    )

    diff = build_diff(_snapshot(baseline), candidate)

    assert diff["counts"] == {
        "added": 0,
        "removed": 1,
        "moved": 0,
        "room_changed": 0,
        "modular_updates": 0,
        "group_changes": 0,
    }
    assert [(row["change_type"], row["lesson_id"]) for row in diff["physical"]] == [("REMOVED", 1)]


def test_diff_same_position_tie_consumes_the_first_base_lesson():
    baseline = (
        _lesson(1, date(2026, 9, 7), offset=0),
        _lesson(2, date(2026, 9, 7), offset=50),
    )
    candidate = CandidateSchedule((_lesson(10, date(2026, 9, 7), offset=50),))

    diff = build_diff(_snapshot(baseline), candidate)

    assert diff["counts"]["modular_updates"] == 1
    assert diff["counts"]["removed"] == 1
    assert diff["modular"][0]["lesson_id"] == 10
    assert diff["modular"][0]["before"] == [{"module_id": 1, "offset_minutes": 0, "minutes": 50}]
    assert [(row["change_type"], row["lesson_id"]) for row in diff["physical"]] == [("REMOVED", 2)]


def test_diff_does_not_consume_a_base_lesson_for_an_unknown_candidate_assignment():
    baseline = (_lesson(1, date(2026, 9, 7)),)
    ghost = replace(_lesson(9, date(2026, 9, 8)), assignment_id=99, source_lesson_id=1)

    diff = build_diff(_snapshot(baseline), CandidateSchedule((ghost,)))

    assert diff["counts"]["removed"] == 1
    assert diff["counts"]["added"] == 0
    assert diff["counts"]["moved"] == 0
    assert [(row["change_type"], row["lesson_id"]) for row in diff["physical"]] == [("REMOVED", 1)]


def test_diff_ignores_protected_and_compares_relocated_lessons_from_the_published_place():
    monday, tuesday = date(2026, 9, 7), date(2026, 9, 8)
    published = _lesson(1, monday)
    moved = replace(_lesson(1, tuesday), room_id=2)
    protected = _lesson(2, date(2026, 9, 9), offset=50)
    snapshot = replace(
        _snapshot((moved, protected)),
        protected_lessons=(moved, protected),
        relocated_from={1: published},
    )
    candidate = CandidateSchedule((moved, replace(protected, room_id=9)))

    diff = build_diff(snapshot, candidate)

    assert diff["counts"]["moved"] == 1
    assert diff["counts"]["room_changed"] == 0
    assert diff["counts"]["removed"] == 0
    assert [
        (row["change_type"], row["lesson_id"], row["before"]["date"], row["after"]["date"])
        for row in diff["physical"]
    ] == [("MOVED", 1, "2026-09-07", "2026-09-08")]


def test_diff_orders_physical_and_modular_rows_by_class_subject_and_lesson():
    second = replace(
        ASSIGNMENT,
        assignment_id=2,
        class_ids=(2,),
        subject_id=1,
        modules=(ModuleRequirement(1, 1, 200),),
    )
    baseline = (
        _lesson(5, date(2026, 9, 7), offset=0),
        _lesson(2, date(2026, 9, 8), offset=0),
        replace(
            _lesson(3, date(2026, 9, 9), offset=0),
            assignment_id=2,
            slices=(ModuleSlice(3, 1, 0, 50),),
        ),
    )
    candidate = CandidateSchedule(
        (
            replace(_lesson(5, date(2026, 9, 10), offset=50), source_lesson_id=5),
            replace(
                _lesson(3, date(2026, 9, 10), offset=50),
                assignment_id=2,
                source_lesson_id=3,
                slices=(ModuleSlice(3, 1, 50, 50),),
            ),
        )
    )

    snapshot = replace(_snapshot(()), assignments=(ASSIGNMENT, second), baseline_lessons=baseline)
    diff = build_diff(snapshot, candidate)

    assert [
        (row["class_id"], row["subject_id"], row["lesson_id"], row["change_type"])
        for row in diff["physical"]
    ] == [
        (1, 1, 2, "REMOVED"),
        (1, 1, 5, "MOVED"),
        (2, 1, 3, "MOVED"),
    ]
    assert [(row["class_id"], row["subject_id"], row["lesson_id"]) for row in diff["modular"]] == [
        (1, 1, 5),
        (2, 1, 3),
    ]


def test_diff_matches_same_position_through_the_index_without_same_position_scan(monkeypatch):
    import app.scheduler.application.publishing as publishing

    def forbidden(_left, _right):
        raise AssertionError("same-position matching must not scan every unmatched base lesson")

    monkeypatch.setattr(publishing, "_same_position", forbidden, raising=False)
    baseline = (
        _lesson(1, date(2026, 9, 7), offset=0),
        _lesson(2, date(2026, 9, 8), offset=50),
    )
    candidate = CandidateSchedule((_lesson(9, date(2026, 9, 8), offset=50),))

    diff = build_diff(_snapshot(baseline), candidate)

    assert diff["counts"]["removed"] == 1
    assert diff["modular"] == []
