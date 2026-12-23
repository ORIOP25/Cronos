"""Phase 4 S13a: subject windows, module holds and simultaneous limits.

Risk scenarios F4-R14, R23, R33, R42 and R44, plus a seeded brute force
comparison of the hold and concurrency gates against recomputation from scratch.
"""

from __future__ import annotations

import random
from collections import defaultdict
from dataclasses import replace
from datetime import date, time, timedelta
from time import monotonic
from types import SimpleNamespace

import pytest

from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    GridSlot,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import (
    ValidationViolationCode,
    lesson_violations,
    simultaneous_limit_violations,
    validate_candidate,
)
from app.scheduler.domain.capacity import is_released_from_window
from app.scheduler.domain.diagnostics import (
    DiagnosisCode,
    unplaced_cause_map,
    unplaced_rule_sentences,
)
from app.scheduler.domain.priorities import DEFAULT_LEVELS, PriorityWeights
from app.scheduler.domain.projection import (
    FutureLesson,
    ModuleRequirement,
    ModuleSlice,
    UnplacedModule,
    project_module_slices,
)
from app.scheduler.domain.rule_primitives import (
    AssignmentBlock,
    ClassHourRules,
    ModuleHold,
    RoleMarginDay,
    SchoolRuleSet,
    SimultaneousLimit,
    TeacherWeekLimit,
)
from app.scheduler.domain.school_rules import (
    RuleKind,
    RuleTarget,
    SchoolRule,
    TargetKind,
    rule_sentence,
)
from app.scheduler.domain.serialization import candidate_digest
from app.scheduler.domain.subject_gate import SubjectGate
from app.scheduler.infrastructure import class_day_repair as repair_module
from app.scheduler.infrastructure.annual_model import QuotaDistribution, plan_annual_quotas
from app.scheduler.infrastructure.class_day_compaction import compact_class_days
from app.scheduler.infrastructure.class_day_repair import repair_class_days
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.occurrences import _subject_rule_exclusions
from app.scheduler.infrastructure.placement_model import (
    _AssignmentScope,
    _build_scope_state,
    _estimated_variables,
    _scope_cache_key,
    _unrestricted_scope,
    _WindowScope,
    solve_placement,
)
from app.scheduler.infrastructure.recovery_construction import construct_recovery
from app.scheduler.infrastructure.rule_translation import RuleScope, translate_rules
from tests.unit.test_scheduler_class_hours_construction_v1 import (
    MONDAY,
    OWN,
    SHARED,
    WEDNESDAY,
)
from tests.unit.test_scheduler_class_hours_construction_v1 import (
    _school as _class_hour_school,
)

TZ = "Europe/Lisbon"
ORIGIN = date(2026, 9, 21)  # Monday
B1, B2 = 1, 2
B1_STARTS = (time(9, 0), time(10, 10), time(14, 0))
B2_STARTS = (time(8, 30), time(9, 40), time(14, 30))


def day(offset: int) -> date:
    return ORIGIN + timedelta(days=offset)


def _slot(offset: int, start: time, building: int | None = None):
    return normalize_period(
        day(offset), start, time(start.hour + 1, start.minute), TZ, building_id=building
    )


def _assignment(
    identity: int,
    *,
    classes: tuple[int, ...] = (10,),
    teacher: int = 1,
    subject: int = 10,
    modules: tuple[tuple[int, int], ...] = ((1, 60),),
    rooms: frozenset[int] = frozenset({100}),
) -> Assignment:
    return Assignment(
        identity,
        classes,
        subject,
        teacher,
        rooms,
        tuple(
            ModuleRequirement(module_id, sequence, minutes)
            for sequence, (module_id, minutes) in enumerate(modules, start=1)
        ),
    )


def _snapshot(
    assignments,
    periods,
    *,
    slots=None,
    executed=None,
    protected=(),
    rules=None,
    **changes,
) -> PlanningSnapshot:
    values = {
        "strategy": SchedulingStrategy.COMPLETE_GENERATION,
        "origin": ORIGIN,
        "preferred_end_date": ORIGIN + timedelta(days=120),
        "hard_end_date": ORIGIN + timedelta(days=150),
        "timezone_name": TZ,
        "grid_slots": tuple(
            dict.fromkeys(
                GridSlot(row.school_date.weekday(), row.start_local, row.end_local, row.building_id)
                for row in periods
            )
        )
        if slots is None
        else tuple(slots),
        "assignments": tuple(assignments),
        "executed_minutes": executed or {},
        "blocked_dates": frozenset(),
        "unavailable": (),
        "protected_lessons": tuple(protected),
        "school_rules": rules,
    }
    values.update(changes)
    return PlanningSnapshot(**values)


def _rule(
    kind: RuleKind,
    *,
    subjects=(),
    modules=(),
    teachers=(),
    classes=(),
    buildings=(),
    identity=1,
    **fields,
) -> SchoolRule:
    targets = (
        *(RuleTarget(TargetKind.SUBJECT, row) for row in subjects),
        *(RuleTarget(TargetKind.MODULE, row) for row in modules),
        *(RuleTarget(TargetKind.TEACHER, row) for row in teachers),
        *(RuleTarget(TargetKind.CLASS, row) for row in classes),
        *(RuleTarget(TargetKind.BUILDING, row) for row in buildings),
    )
    return SchoolRule(kind, targets, len(targets), id=identity, **fields)


def _scope(snapshot, periods, *, dates=None, names=None) -> RuleScope:
    return RuleScope(
        timezone_name=snapshot.timezone_name,
        dates=tuple(sorted(set(dates or [row.school_date for row in periods]))),
        assignments=snapshot.assignments,
        building_on=snapshot.class_building_on,
        has_buildings=bool(snapshot.class_building_ids),
        names=names or {},
    )


def _with_rules(snapshot, periods, *rules, dates=None, names=None):
    effects = translate_rules(rules, _scope(snapshot, periods, dates=dates, names=names))
    target = replace(
        snapshot,
        unavailable=(*snapshot.unavailable, *effects.unavailable),
        school_rules=effects.school_rules,
    )
    return target, effects


def _lesson(assignment: Assignment, when, lesson_id: int, *, module_id: int | None = None):
    credit = min(when.duration_minutes, 60)
    module = assignment.modules[0].module_id if module_id is None else module_id
    return ScheduledLesson(
        lesson_id,
        assignment.assignment_id,
        when,
        min(assignment.eligible_room_ids),
        credit,
        (ModuleSlice(lesson_id, module, 0, credit),),
    )


def _building_school(assignments, *, days=(0,)):
    """Two buildings with different hours and one shared teacher marked only in B1."""
    starts = {B1: B1_STARTS, B2: B2_STARTS}
    periods = tuple(
        _slot(offset, start, building)
        for offset in days
        for building, rows in starts.items()
        for start in rows
    )
    slots = tuple(
        dict.fromkeys(
            GridSlot(row.school_date.weekday(), row.start_local, row.end_local, row.building_id)
            for row in periods
        )
    )
    buildings = defaultdict(list)
    for row in periods:
        buildings[row.building_id].append(row)
    # Teacher 3 teaches in both buildings and has marks (availability) only in B1.
    shared = tuple(Unavailability(UnavailableResource.TEACHER, 3, row) for row in buildings[B2])
    snapshot = _snapshot(
        assignments,
        periods,
        slots=slots,
        unavailable=shared,
        class_building_ids={
            10: B1,
            11: B2,
            12: B1,
            13: B2,
            14: B1,
            15: B2,
            16: B1,
        },
        room_building={100: B1, 102: B1, 103: B1, 101: B2, 104: B2},
        building_grid={B1: B1, B2: B2},
    )
    return snapshot, periods


# ------------------------------------------------------------------ window


def test_subject_window_union_blocks_the_complement_of_allowed_hours():
    assignments = (_assignment(1),)
    periods = tuple(_slot(offset, start) for offset in range(5) for start in B1_STARTS)
    snapshot = _snapshot(assignments, periods)
    rules = (
        _rule(
            RuleKind.SUBJECT_WINDOW,
            subjects=(10,),
            weekdays=(1, 4),
            start_time=time(14),
            end_time=time(18),
            starts_on=day(0),
            ends_on=day(4),
            identity=1,
        ),
        _rule(
            RuleKind.SUBJECT_WINDOW,
            subjects=(10,),
            weekdays=(2,),
            start_time=time(15),
            end_time=time(18),
            starts_on=day(0),
            ends_on=day(4),
            identity=2,
        ),
    )
    target, _effects = _with_rules(
        snapshot,
        periods,
        *rules,
        dates=[day(offset) for offset in range(7)],
    )
    translated = target.school_rules

    def blocked(offset: int, start: time, end: time) -> bool:
        when = normalize_period(day(offset), start, end, TZ)
        return translated.blocks(1, when)

    # Monday and Thursday have no window in force: the whole day is blocked.
    assert blocked(0, time(9), time(10)) is True
    assert blocked(0, time(14), time(15)) is True
    assert blocked(3, time(9), time(10)) is True
    # Tuesday 09:00-10:00 is outside its 14:00-18:00 window; 14:00-15:00 fits.
    assert blocked(1, time(9), time(10)) is True
    assert blocked(1, time(13), time(15)) is True
    assert blocked(1, time(14), time(15)) is False
    assert blocked(1, time(14), time(18)) is False
    assert blocked(1, time(17), time(19)) is True
    # Wednesday only allows 15:00-18:00.
    assert blocked(2, time(14), time(15)) is True
    assert blocked(2, time(15), time(16)) is False
    # Friday follows the first window; Saturday/Sunday are outside its range.
    assert blocked(4, time(14), time(15)) is False
    assert blocked(5, time(9), time(10)) is False
    assert blocked(6, time(9), time(10)) is False


def test_subject_window_merges_touching_ranges_before_checking_a_lesson():
    periods = (_slot(0, time(14)),)
    snapshot = _snapshot((_assignment(1),), periods)
    rules = (
        _rule(
            RuleKind.SUBJECT_WINDOW,
            subjects=(10,),
            weekdays=(0,),
            start_time=time(14),
            end_time=time(15),
            identity=1,
        ),
        _rule(
            RuleKind.SUBJECT_WINDOW,
            subjects=(10,),
            weekdays=(0,),
            start_time=time(15),
            end_time=time(16),
            identity=2,
        ),
    )
    target, _effects = _with_rules(
        snapshot, periods, *rules, dates=[day(0)], names={(TargetKind.SUBJECT, 10): "Matemática"}
    )
    translated = target.school_rules

    assert translated.blocks(1, normalize_period(day(0), time(14), time(16), TZ)) is False
    assert translated.blocks(1, normalize_period(day(0), time(15), time(16), TZ)) is False
    assert translated.blocks(1, normalize_period(day(0), time(13), time(15), TZ)) is True


def test_subject_window_with_buildings_blocks_only_the_targeted_building():
    assignments = (
        _assignment(1, classes=(10,), teacher=3, subject=10, rooms=frozenset({100})),
        _assignment(2, classes=(11,), teacher=3, subject=10, rooms=frozenset({101})),
    )
    snapshot, periods = _building_school(assignments)
    rules = (
        _rule(
            RuleKind.SUBJECT_WINDOW,
            subjects=(10,),
            buildings=(B1,),
            weekdays=(1, 4),
            start_time=time(14),
            end_time=time(18),
            starts_on=day(0),
            ends_on=day(4),
            identity=1,
        ),
        _rule(
            RuleKind.SUBJECT_WINDOW,
            subjects=(10,),
            buildings=(B1,),
            weekdays=(2,),
            start_time=time(15),
            end_time=time(18),
            starts_on=day(0),
            ends_on=day(4),
            identity=2,
        ),
    )
    target, _effects = _with_rules(
        snapshot, periods, *rules, dates=[day(offset) for offset in range(7)]
    )
    translated = target.school_rules

    def blocked(identity: int, offset: int, start: time, building: int) -> bool:
        when = normalize_period(
            day(offset), start, time(start.hour + 1, start.minute), TZ, building_id=building
        )
        return translated.blocks(identity, when)

    # Building 1's own class follows the union window.
    assert blocked(1, 0, time(14), B1) is True  # Monday has no window
    assert blocked(1, 1, time(9), B1) is True  # Tuesday before 14:00
    assert blocked(1, 1, time(14), B1) is False  # Tuesday 14:00-15:00
    assert blocked(1, 2, time(14), B1) is True  # Wednesday before 15:00
    assert blocked(1, 3, time(9), B1) is True  # Thursday whole day
    assert blocked(1, 4, time(14), B1) is False  # Friday 14:00-15:00
    # The class in building 2 is not reached by a building-1 window.
    assert blocked(2, 0, time(14), B2) is False
    assert blocked(2, 1, time(8), B2) is False
    assert blocked(2, 1, time(14), B2) is False


# ------------------------------------------------------------------ module hold (R14)


def _three_module_assignment() -> Assignment:
    return _assignment(1, subject=10, modules=((101, 60), (102, 60), (103, 60)))


def _mod_hold_rules(days, module_id: int = 102) -> SchoolRuleSet:
    return SchoolRuleSet(module_holds=(ModuleHold(1, module_id, tuple(days)),))


def _placed_minutes(snapshot, candidate) -> int:
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    total = 0
    for lesson in candidate.lessons:
        assignment = assignments[lesson.assignment_id]
        total += min(
            lesson.credit_minutes,
            sum(module.required_minutes for module in assignment.modules),
        )
    return total


def _positions(candidate) -> set:
    return {(row.assignment_id, row.period) for row in candidate.lessons}


def _held_slice_minutes(candidate, module_id: int, days) -> int:
    return sum(
        slice_.credit_minutes
        for lesson in candidate.lessons
        for slice_ in lesson.slices
        if slice_.module_id == module_id and lesson.period.school_date in days
    )


def _construct_with_rules(snapshot, periods):
    candidate = construct_schedule(snapshot, periods, deadline=monotonic() + 60, allow_partial=True)
    assert candidate is not None
    report = validate_candidate(snapshot, candidate)
    assert report.valid, [row.message for row in report.violations[:5]]
    return candidate


def _recover_with_rules(snapshot, periods):
    updated = replace(snapshot, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY)
    candidate = construct_recovery(updated, periods, deadline=monotonic() + 60, allow_partial=True)
    assert candidate is not None
    report = validate_candidate(updated, candidate)
    assert report.valid, [row.message for row in report.violations[:5]]
    return candidate


def _exact_with_rules(snapshot, periods):
    outcome = solve_placement(
        snapshot,
        periods,
        time_limit_seconds=15,
        num_workers=1,
        random_seed=1,
        stop_at_first_complete=True,
    )
    assert outcome.candidate is not None, outcome.message
    report = validate_candidate(snapshot, outcome.candidate)
    assert report.valid, [row.message for row in report.violations[:5]]
    return outcome.candidate


def _optimal_with_rules(snapshot, periods):
    outcome = solve_placement(
        snapshot,
        periods,
        time_limit_seconds=15,
        num_workers=1,
        random_seed=1,
    )
    assert outcome.candidate is not None, outcome.message
    report = validate_candidate(snapshot, outcome.candidate)
    assert report.valid, [row.message for row in report.violations[:5]]
    return outcome.candidate


def _two_module_assignment() -> Assignment:
    return _assignment(1, subject=10, modules=((101, 60), (102, 60)))


def test_executed_credit_in_a_later_module_leaves_the_first_module_held():
    assignment = _two_module_assignment()
    periods = (_slot(0, time(9)), _slot(1, time(9)), _slot(2, time(9)))
    executed = {1: {102: 60}}
    held_first = replace(
        _snapshot((assignment,), periods, executed=executed),
        school_rules=_mod_hold_rules((day(0), day(1)), 101),
    )
    held_second = replace(
        _snapshot((assignment,), periods, executed=executed),
        school_rules=_mod_hold_rules((day(0), day(1)), 102),
    )

    for build in (_construct_with_rules, _recover_with_rules):
        first = build(held_first, periods)
        assert _placed_minutes(held_first, first) == 60
        assert validate_candidate(held_first, first).valid
        assert all(lesson.period.school_date == day(2) for lesson in first.lessons)
        second = build(held_second, periods)
        assert _placed_minutes(held_second, second) == 60
        assert validate_candidate(held_second, second).valid
        assert any(lesson.period.school_date == day(0) for lesson in second.lessons)

    gate_first = SubjectGate.of(held_first)
    gate_second = SubjectGate.of(held_second)
    assert gate_first is not None and gate_second is not None
    assert gate_first.refuses(assignment, periods[0]) is True
    assert gate_second.refuses(assignment, periods[0]) is False

    feasible = replace(held_second, school_rules=_mod_hold_rules((day(0),), 102))
    outcome = solve_placement(
        feasible, periods[:1], time_limit_seconds=10, num_workers=1, stop_at_first_complete=True
    )
    assert outcome.candidate is not None
    assert validate_candidate(feasible, outcome.candidate).valid
    blocked = replace(held_first, school_rules=_mod_hold_rules((day(0),), 101))
    refused = solve_placement(
        blocked, periods[:1], time_limit_seconds=10, num_workers=1, stop_at_first_complete=True
    )
    assert refused.candidate is None


def test_annual_model_uses_the_residual_module_sequence_after_per_module_executed():
    assignment = _two_module_assignment()
    periods = tuple(_slot(offset, time(9)) for offset in (*range(5), *range(7, 12)))
    snapshot = _snapshot((assignment,), periods, executed={1: {102: 60}})
    held_first = replace(
        snapshot,
        school_rules=_mod_hold_rules(tuple(day(offset) for offset in range(5)), 101),
    )
    held_second = replace(
        snapshot,
        school_rules=_mod_hold_rules(tuple(day(offset) for offset in range(5)), 102),
    )

    first_plan = plan_annual_quotas(held_first, periods, time_limit_seconds=10)
    second_plan = plan_annual_quotas(held_second, periods, time_limit_seconds=10)

    assert first_plan.distribution is not None
    assert second_plan.distribution is not None
    assert (
        sum(
            count
            for (owner, week, _), count in first_plan.distribution.counts.items()
            if owner == 1 and week == 0
        )
        == 0
    )
    assert (
        sum(
            count
            for (owner, week, _), count in second_plan.distribution.counts.items()
            if owner == 1 and week == 0
        )
        == 1
    )


def test_protected_lessons_keep_their_calendar_position_in_the_residual_sequence():
    assignment = _two_module_assignment()
    periods = (_slot(0, time(9)), _slot(1, time(9)))
    protected = ScheduledLesson(
        90,
        1,
        periods[1],
        100,
        30,
        (ModuleSlice(90, 101, 0, 30),),
    )
    snapshot = _snapshot(
        (assignment,),
        periods,
        protected=(protected,),
        rules=SchoolRuleSet(module_holds=(ModuleHold(1, 102, (day(0),)),)),
    )
    gate = SubjectGate.of(snapshot)
    assert gate is not None
    assert gate.refuses(assignment, periods[0]) is False


@pytest.mark.parametrize("seed", range(1, 9))
def test_residual_sequence_gate_matches_project_module_slices_per_module(seed):
    draw = random.Random(seed)
    assignment = _assignment(
        1,
        subject=10,
        modules=tuple((100 + index, draw.choice((60, 120))) for index in (1, 2, 3)),
    )
    executed = {
        module.module_id: draw.choice((0, module.required_minutes // 2, module.required_minutes))
        for module in assignment.modules
    }
    holds = tuple(
        ModuleHold(
            1,
            module.module_id,
            tuple(sorted({day(draw.randrange(3)) for _ in range(draw.randint(0, 2))})),
        )
        for module in assignment.modules
        if draw.random() < 0.7
    )
    periods = tuple(
        _slot(offset, start) for offset in range(4) for start in (time(9), time(10, 10))
    )
    snapshot = _snapshot(
        (assignment,),
        periods,
        executed={1: executed},
        rules=SchoolRuleSet(module_holds=holds),
    )
    gate = SubjectGate.of(snapshot)
    assert gate is not None
    residual = sum(
        module.required_minutes - executed[module.module_id] for module in assignment.modules
    )
    placed: list = []
    used_credit = 0
    for period in periods:
        if used_credit + period.duration_minutes > residual:
            continue
        trial = sorted((*placed, period), key=lambda row: (row.school_date, row.start_local))
        futures = tuple(
            FutureLesson(
                number,
                row.school_date,
                row.start_local.hour * 60 + row.start_local.minute,
                row.duration_minutes,
                row.duration_minutes,
            )
            for number, row in enumerate(trial, start=1)
        )
        slices = project_module_slices(
            assignment.modules,
            completed_minutes=executed,
            lessons=futures,
            require_complete=False,
        )
        target = len(trial)
        modules = {row.module_id for row in slices if row.lesson_id == target}
        expected = any(
            hold.module_id in modules and period.school_date in hold.days for hold in holds
        )
        target_lesson = ScheduledLesson(
            target,
            1,
            period,
            min(assignment.eligible_room_ids),
            period.duration_minutes,
            tuple(row for row in slices if row.lesson_id == target),
        )
        codes = {
            row.code
            for row in lesson_violations(snapshot, target_lesson, assignments={1: assignment})
        }
        assert (ValidationViolationCode.MODULE_HOLD in codes) is expected
        assert gate.refuses(assignment, period) is expected
        if not expected:
            gate.add(1, period)
            placed.append(period)
            used_credit += period.duration_minutes


def test_hold_model_uses_cumulative_variables_and_counts_them():
    assignment = _two_module_assignment()
    periods = tuple(_slot(offset, time(9)) for offset in range(5))
    plain = _snapshot((assignment,), periods)
    held = replace(plain, school_rules=_mod_hold_rules((day(0),), 101))
    plain_scope = _unrestricted_scope(plain, periods)
    held_scope = _unrestricted_scope(held, periods)

    plain_state = _build_scope_state(plain, plain_scope)
    held_state = _build_scope_state(held, held_scope)

    assert len(held_state.model.Proto().variables) > len(plain_state.model.Proto().variables)
    plain_estimate = _estimated_variables(plain_scope)
    assert _estimated_variables(plain_scope, plain) == plain_estimate
    assert _estimated_variables(held_scope, held) >= plain_estimate + len(periods)
    assert _estimated_variables(plain_scope, replace(plain, school_rules=SchoolRuleSet())) == (
        plain_estimate
    )


def test_f4_r14_constructors_and_exact_model_keep_the_module_hold():
    assignment = _three_module_assignment()
    periods = (
        _slot(0, time(9)),
        _slot(1, time(9)),
        _slot(1, time(10, 10)),
        _slot(2, time(9)),
        _slot(2, time(10, 10)),
    )
    plain = _snapshot((assignment,), periods)
    held_days = (day(0), day(1))
    held = replace(plain, school_rules=_mod_hold_rules(held_days))

    for build in (_construct_with_rules, _recover_with_rules, _exact_with_rules):
        candidate = build(held, periods)
        assert not candidate.unplaced
        assert _placed_minutes(held, candidate) == 180
        assert _held_slice_minutes(candidate, 101, held_days) > 0
        assert _held_slice_minutes(candidate, 102, held_days) == 0
        assert all(
            lesson.period.school_date >= day(2)
            for lesson in candidate.lessons
            if lesson.slices and lesson.slices[0].module_id != 101
        )
        plain_candidate = build(plain, periods)
        assert _placed_minutes(plain, plain_candidate) == 180


def test_f4_r14_annual_and_window_models_keep_the_hold():
    assignment = _three_module_assignment()
    periods = (
        _slot(0, time(9)),
        *(_slot(offset, time(9)) for offset in range(7, 12)),
        _slot(14, time(9)),
        _slot(14, time(10, 10)),
    )
    plain = _snapshot((assignment,), periods)
    held_days = tuple(day(offset) for offset in range(7, 12))
    held = replace(plain, school_rules=_mod_hold_rules(held_days))

    plain_plan = plan_annual_quotas(plain, periods, time_limit_seconds=10)
    held_plan = plan_annual_quotas(held, periods, time_limit_seconds=10)
    assert plain_plan.distribution is not None
    assert held_plan.distribution is not None
    by_week = {
        week: sum(
            count
            for (owner, _week, _duration), count in held_plan.distribution.counts.items()
            if owner == 1 and _week == week
        )
        for week in range(3)
    }
    assert by_week[1] <= 1, (by_week, held_plan.distribution.counts)
    assert sum(by_week.values()) == 3
    assert by_week[2] >= 2

    outcome = solve_placement(
        held,
        periods,
        distribution=held_plan.distribution,
        time_limit_seconds=15,
        num_workers=1,
        random_seed=1,
    )
    assert outcome.candidate is not None, outcome.message
    assert not outcome.candidate.unplaced
    report = validate_candidate(held, outcome.candidate)
    assert report.valid, [row.message for row in report.violations[:5]]
    assert _held_slice_minutes(outcome.candidate, 102, held_days) == 0


def test_the_window_model_refuses_a_held_day_and_keeps_the_credit_before_it():
    assignment = _three_module_assignment()
    held_day = day(7)
    periods = (
        _slot(0, time(9)),
        _slot(7, time(9)),
        _slot(8, time(9)),
        _slot(9, time(9)),
    )
    snapshot = replace(
        _snapshot((assignment,), periods),
        school_rules=_mod_hold_rules((held_day,)),
    )
    distribution = QuotaDistribution(
        counts={(1, 0, 60): 1, (1, 1, 60): 2},
        final_groups={1: (1, 60)},
    )
    outcome = solve_placement(
        snapshot,
        periods,
        distribution=distribution,
        time_limit_seconds=15,
        num_workers=1,
        random_seed=1,
    )
    assert outcome.candidate is not None, outcome.message
    assert not outcome.candidate.unplaced
    assert validate_candidate(snapshot, outcome.candidate).valid
    assert all(lesson.period.school_date != held_day for lesson in outcome.candidate.lessons)
    assert _held_slice_minutes(outcome.candidate, 102, (held_day,)) == 0
    ordered = sorted(outcome.candidate.lessons, key=lambda row: row.period.start_utc)
    assert [slice_.module_id for lesson in ordered for slice_ in lesson.slices] == [
        101,
        102,
        103,
    ]


def test_the_window_cache_key_carries_the_credit_already_placed():
    assignment = _three_module_assignment()
    periods = (_slot(0, time(9)), _slot(7, time(9)))
    row = _AssignmentScope(assignment, periods, None, 60, None, periods, True, 0)
    scope = _WindowScope(1, periods, {1: row}, (), {})
    moved = _WindowScope(1, periods, {1: replace(row, prior_credit=120)}, (), {})

    assert _scope_cache_key(scope, "s") != _scope_cache_key(moved, "s")


def test_f4_r33_started_module_has_no_lessons_on_held_days():
    assignment = _three_module_assignment()
    periods = (
        _slot(0, time(9)),
        _slot(1, time(9)),
        _slot(2, time(9)),
        _slot(2, time(10, 10)),
    )
    plain = _snapshot((assignment,), periods, executed={1: {101: 60, 102: 10}})
    held_days = (day(0), day(1))
    held = replace(plain, school_rules=_mod_hold_rules(held_days))

    for build in (_construct_with_rules, _recover_with_rules, _exact_with_rules):
        candidate = build(held, periods)
        assert not candidate.unplaced
        assert _placed_minutes(held, candidate) == 110
        assert all(lesson.period.school_date >= day(2) for lesson in candidate.lessons)
        assert _held_slice_minutes(candidate, 102, held_days) == 0


def _hold_rule(**fields) -> SchoolRule:
    return _rule(
        RuleKind.NO_LESSONS,
        subjects=(10,),
        modules=(102,),
        ends_on=day(1),
        identity=7,
        **fields,
    )


def test_f4_r14_module_hold_translates_to_the_second_module_and_validator_rejects_it():
    assignment = _three_module_assignment()
    periods = (_slot(0, time(9)), _slot(1, time(9)), _slot(2, time(9)))
    snapshot = _snapshot((assignment,), periods)
    names = {
        (TargetKind.SUBJECT, 10): "Matemática",
        (TargetKind.MODULE, 102): "Módulo B",
    }
    target, effects = _with_rules(snapshot, periods, _hold_rule(), names=names)
    translated = target.school_rules

    assert translated.module_holds == (ModuleHold(1, 102, (day(0), day(1))),)
    (hold,) = translated.module_holds
    assert (hold.assignment_id, hold.module_id, hold.days) == (
        1,
        102,
        (day(0), day(1)),
    )
    assert hold.sentence == rule_sentence(_hold_rule(), names)
    assert effects.school_rules is translated

    monday = _lesson(assignment, periods[0], 1, module_id=101)
    tuesday = _lesson(assignment, periods[1], 2, module_id=102)
    wednesday = _lesson(assignment, periods[2], 3, module_id=103)
    candidate = CandidateSchedule(lessons=(monday, tuesday, wednesday))

    codes = {row.code for row in validate_candidate(target, candidate).violations}
    assert ValidationViolationCode.MODULE_HOLD in codes
    assert ValidationViolationCode.MODULE_HOLD not in {
        row.code for row in validate_candidate(target, CandidateSchedule((monday,))).violations
    }

    gate = SubjectGate.of(target)
    assert gate is not None
    assert gate.refuses(assignment, periods[0]) is False  # first lesson carries module 101
    gate.add(assignment.assignment_id, periods[0])
    assert gate.refuses(assignment, periods[1]) is True  # second lesson carries held module
    # After the hold the same second lesson position is allowed.
    assert gate.refuses(assignment, periods[2]) is False


def test_f4_r33_a_started_module_refuses_every_held_day_and_continues_after():
    assignment = _three_module_assignment()
    periods = (
        _slot(0, time(9)),
        _slot(0, time(10, 10)),
        _slot(1, time(9)),
        _slot(2, time(9)),
    )
    snapshot = _snapshot((assignment,), periods, executed={1: {101: 60, 102: 10}})
    target, _effects = _with_rules(snapshot, periods, _hold_rule())
    gate = SubjectGate.of(target)
    assert gate is not None

    assert [gate.refuses(assignment, row) for row in periods[:3]] == [True, True, True]
    assert gate.refuses(assignment, periods[3]) is False


def test_a_protected_lesson_credit_starts_a_module_and_facts_never_break_a_hold():
    assignment = _three_module_assignment()
    periods = (_slot(0, time(9)), _slot(1, time(9)), _slot(2, time(9)))
    protected = ScheduledLesson(
        90,
        1,
        periods[1],  # Tuesday, a held day
        100,
        10,
        (ModuleSlice(90, 102, 0, 10),),
    )
    snapshot = _snapshot((assignment,), periods, executed={1: {101: 60}}, protected=(protected,))
    target, _effects = _with_rules(snapshot, periods, _hold_rule())

    assert ValidationViolationCode.MODULE_HOLD not in {
        row.code for row in lesson_violations(target, protected, protected_ids=frozenset({90}))
    }

    gate = SubjectGate.of(target)
    assert gate is not None
    # Executed 60 + protected credit 10 puts the next lesson inside module 102.
    assert gate.refuses(assignment, periods[0]) is True
    assert gate.refuses(assignment, periods[2]) is False


def test_module_hold_releases_a_future_published_lesson_inside_the_stability_window():
    assignment = _three_module_assignment()
    periods = (_slot(0, time(9)),)
    rules = SchoolRuleSet(module_holds=(ModuleHold(1, 102, (day(0),)),))
    when = periods[0]
    now_utc = when.start_utc - timedelta(days=1)

    def released(module_id: int, day_offset: int = 0) -> bool:
        when_at = _slot(day_offset, time(9))
        lesson = _lesson(assignment, when_at, 1, module_id=module_id)
        return is_released_from_window(
            lesson,
            assignment,
            now_utc=now_utc,
            protected_dates=frozenset({day(day_offset)}),
            blocked_dates=frozenset(),
            class_blocked_dates={},
            unavailable=(),
            school_rules=rules,
        )

    assert released(102) is True
    assert released(101) is False
    assert released(102, 1) is False  # outside the held day


# ------------------------------------------------------------------ simultaneous limits (R23, R44)


def _slice_lesson(lesson_id, assignment, when, module_id, offset=0):
    return ScheduledLesson(
        lesson_id,
        assignment.assignment_id,
        when,
        min(assignment.eligible_room_ids),
        60,
        (ModuleSlice(lesson_id, module_id, offset, 60),),
    )


def test_repair_releases_only_the_lesson_the_hold_refuses_after_a_release(monkeypatch):
    monkeypatch.setattr(repair_module._Repair, "absorb", lambda self: False)
    assignment = _assignment(
        1,
        classes=(10,),
        teacher=1,
        subject=10,
        modules=((101, 60), (102, 60), (103, 600)),
        rooms=frozenset({100}),
    )
    offsets = (1, 2, 4, 5, 7, 8, 9, 11, 12, 14)
    samplings = ((0, time(9)), (0, time(13))) + tuple((offset, time(9)) for offset in offsets)
    lesson_periods = tuple(_slot(offset, start) for offset, start in samplings)
    assert len(lesson_periods) == 12
    periods = tuple(
        _slot(offset, time(hour)) for offset in (0, *offsets) for hour in (9, 10, 11, 12, 13)
    )
    futures = tuple(
        FutureLesson(
            number,
            period.school_date,
            period.start_local.hour * 60 + period.start_local.minute,
            period.duration_minutes,
            60,
        )
        for number, period in enumerate(lesson_periods, start=1)
    )
    slices = project_module_slices(assignment.modules, completed_minutes={}, lessons=futures)
    by_lesson: dict[int, list] = defaultdict(list)
    for row in slices:
        by_lesson[row.lesson_id].append(row)
    candidate = CandidateSchedule(
        tuple(
            ScheduledLesson(number, 1, period, 100, 60, tuple(by_lesson[number]))
            for number, period in enumerate(lesson_periods, start=1)
        )
    )
    unavailable = tuple(
        Unavailability(UnavailableResource.TEACHER, 1, row)
        for row in periods
        if row not in lesson_periods
    )
    snapshot = _snapshot(
        (assignment,),
        periods,
        unavailable=unavailable,
        rules=SchoolRuleSet(
            class_hours=ClassHourRules(lunch_turns=((None, ((600, 780),)),)),
            module_holds=(ModuleHold(1, 102, (day(1), day(4))),),
        ),
    )

    result = repair_class_days(
        snapshot, periods, candidate, weights=PriorityWeights(dict(DEFAULT_LEVELS))
    )

    kept = {row.period for row in result.lessons}
    assert validate_candidate(snapshot, result).valid
    assert lesson_periods[1] not in kept
    assert lesson_periods[2] not in kept
    assert lesson_periods[4] in kept
    assert _held_slice_minutes(result, 102, (day(1), day(4))) == 0
    assert kept == {lesson_periods[0], *lesson_periods[3:]}


def test_class_day_compaction_keeps_the_simultaneous_limit():
    first = _assignment(
        1,
        classes=(10,),
        teacher=1,
        subject=10,
        modules=((101, 120),),
        rooms=frozenset({100}),
    )
    second = _assignment(
        2,
        classes=(11,),
        teacher=2,
        subject=10,
        modules=((102, 60),),
        rooms=frozenset({101}),
    )
    periods = tuple(_slot(0, time(hour)) for hour in (9, 10, 11))
    plain = _snapshot((first, second), periods)
    limited = replace(
        plain,
        school_rules=SchoolRuleSet(simultaneous_limits=(SimultaneousLimit((1, 2), (day(0),), 1),)),
    )
    candidate = CandidateSchedule(
        (
            _slice_lesson(1, first, periods[0], 101, 0),
            _slice_lesson(2, first, periods[2], 101, 60),
            _slice_lesson(3, second, periods[1], 102, 0),
        )
    )
    weights = PriorityWeights(dict(DEFAULT_LEVELS))

    plain_result = compact_class_days(plain, candidate, weights)
    limited_result = compact_class_days(limited, candidate, weights)

    assert {(row.lesson_id, row.period) for row in plain_result.lessons} != {
        (row.lesson_id, row.period) for row in candidate.lessons
    }
    assert {(row.lesson_id, row.period) for row in limited_result.lessons} == {
        (row.lesson_id, row.period) for row in candidate.lessons
    }
    assert validate_candidate(limited, limited_result).valid


def _hold_repair_school(joint: bool = False):
    assignment = _assignment(
        1,
        classes=(10, 11) if joint else (10,),
        teacher=1,
        subject=10,
        modules=((101, 60), (102, 60), (103, 60)),
        rooms=frozenset({100}),
    )
    parts = [assignment]
    if joint:
        parts.append(
            _assignment(
                2,
                classes=(12,),
                teacher=2,
                subject=10,
                modules=((201, 60),),
                rooms=frozenset({101}),
            )
        )
    periods = tuple(_slot(offset, time(hour)) for offset in (0, 1) for hour in (9, 10, 11, 12, 13))
    open_periods = {
        _slot(0, time(9)),
        _slot(0, time(13)),
        _slot(1, time(9)),
    }
    unavailable = tuple(
        Unavailability(UnavailableResource.TEACHER, 1, row)
        for row in periods
        if row not in open_periods
    )
    if joint:
        unavailable = (
            *unavailable,
            *(
                Unavailability(UnavailableResource.TEACHER, 2, row)
                for row in periods
                if row != _slot(0, time(9))
            ),
        )
    rules = SchoolRuleSet(
        class_hours=ClassHourRules(lunch_turns=((None, ((600, 780),)),)),
        module_holds=(ModuleHold(1, 102, (day(1),)),),
    )
    if joint:
        rules = replace(
            rules,
            simultaneous_limits=(SimultaneousLimit((1, 2), (day(0), day(1)), 2),),
        )
    snapshot = _snapshot(tuple(parts), periods, unavailable=unavailable, rules=rules)
    candidate = CandidateSchedule(
        (
            _slice_lesson(1, assignment, _slot(0, time(9)), 101),
            _slice_lesson(2, assignment, _slot(0, time(13)), 102),
            _slice_lesson(3, assignment, _slot(1, time(9)), 103),
            *((_slice_lesson(4, parts[1], _slot(0, time(9)), 201),) if joint else ()),
        )
    )
    return snapshot, periods, candidate, assignment


def test_class_day_repair_releases_later_held_lessons_when_a_release_breaks_the_hold():
    snapshot, periods, candidate, _assignment_value = _hold_repair_school()
    plain = replace(snapshot, school_rules=replace(snapshot.school_rules, module_holds=()))
    weights = PriorityWeights(dict(DEFAULT_LEVELS))

    held_result = repair_class_days(snapshot, periods, candidate, weights=weights)
    plain_result = repair_class_days(plain, periods, candidate, weights=weights)

    assert validate_candidate(snapshot, held_result).valid
    assert _held_slice_minutes(held_result, 102, (day(1),)) == 0
    assert _positions(held_result) == {(1, _slot(0, time(9)))}
    assert _positions(plain_result) == {
        (1, _slot(0, time(9))),
        (1, _slot(1, time(9))),
    }


def test_a_joint_lesson_counts_once_and_follows_the_hold_through_repair():
    snapshot, periods, candidate, _assignment_value = _hold_repair_school(joint=True)
    weights = PriorityWeights(dict(DEFAULT_LEVELS))

    result = repair_class_days(snapshot, periods, candidate, weights=weights)

    assert validate_candidate(snapshot, result).valid
    assert _positions(result) == {(1, _slot(0, time(9))), (2, _slot(0, time(9)))}
    assert _held_slice_minutes(result, 102, (day(1),)) == 0
    assert _limit_peak(result, snapshot, 10, (day(0), day(1))) == 2


def test_an_update_moves_published_lessons_out_of_the_new_hold():
    assignment = _three_module_assignment()
    periods = tuple(_slot(offset, time(9)) for offset in range(5))
    baseline = tuple(
        _slice_lesson(index + 1, assignment, periods[index], module_id, 0)
        for index, module_id in enumerate((101, 102, 103))
    )
    plain = _snapshot((assignment,), periods, baseline_lessons=baseline)
    held_days = (day(1), day(2))
    held = replace(plain, school_rules=_mod_hold_rules(held_days))

    plain_candidate = _recover_with_rules(plain, periods)
    held_candidate = _recover_with_rules(held, periods)

    assert validate_candidate(held, held_candidate).valid
    assert _placed_minutes(held, held_candidate) == 180
    assert _placed_minutes(plain, plain_candidate) == 180
    assert {row.period for row in held_candidate.lessons} == {
        periods[0],
        periods[3],
        periods[4],
    }
    assert _held_slice_minutes(held_candidate, 102, held_days) == 0


def test_an_update_moves_a_published_lesson_out_of_a_new_simultaneous_limit():
    first = _assignment(
        1, classes=(10,), teacher=1, subject=10, modules=((101, 60),), rooms=frozenset({100})
    )
    second = _assignment(
        2, classes=(11,), teacher=2, subject=10, modules=((102, 60),), rooms=frozenset({101})
    )
    periods = tuple(_slot(offset, time(hour)) for offset in (0, 1) for hour in (9, 10))
    monday_nine = periods[0]
    baseline = (
        _slice_lesson(1, first, monday_nine, 101, 0),
        _slice_lesson(2, second, monday_nine, 102, 0),
    )
    plain = _snapshot((first, second), periods, baseline_lessons=baseline)
    limited = replace(
        plain,
        school_rules=SchoolRuleSet(simultaneous_limits=(SimultaneousLimit((1, 2), (day(0),), 1),)),
    )

    candidate = _recover_with_rules(limited, periods)

    assert validate_candidate(limited, candidate).valid
    assert sum(row.period.duration_minutes for row in candidate.lessons) == 120
    assert _limit_peak(candidate, limited, 10, (day(0), day(1))) <= 1
    assert any(row.period != monday_nine for row in candidate.lessons)


async def test_a_limit_leaves_the_replaced_lesson_out_but_counts_another_lesson():
    when = normalize_period(day(0), time(9), time(10), TZ)
    rule = SchoolRule(
        RuleKind.MAX_SIMULTANEOUS,
        (RuleTarget(TargetKind.SUBJECT, 10),),
        1,
        params={"max_teachers": 1},
        dates=(day(0),),
        id=1,
    )

    def week(intervals):
        return SimpleNamespace(
            timezone_name=TZ,
            school_rules=(rule,),
            class_building_days=(),
            class_building_ids={},
            has_buildings=False,
            subject_intervals_by_day={(10, day(0)): tuple(intervals)},
            version_id=0,
        )

    lesson = SimpleNamespace(
        id=99,
        stable_key="replaced",
        school_date=day(0),
        starts_at=when.start_utc,
        ends_at=when.end_utc,
        credit_minutes=60,
    )
    assignment = SimpleNamespace(id=1, class_id=10)
    teacher = SimpleNamespace(id=5)

    async def excluded(intervals):
        return await _subject_rule_exclusions(
            None,
            1,
            week(intervals),
            teacher,
            lesson,
            10,
            (assignment,),
        )

    assert await excluded([("replaced", 540, 600)]) == []
    assert await excluded([("replaced", 540, 600), ("replaced", 540, 600)]) == []
    conflict = await excluded([("replaced", 540, 600), ("other", 540, 600)])
    assert [row["code"] for row in conflict] == ["school_rule"]


def _three_teacher_building_school():
    assignments = (
        _assignment(
            1, classes=(10,), teacher=1, subject=10, modules=((1, 60),), rooms=frozenset({100})
        ),
        _assignment(
            2, classes=(11,), teacher=2, subject=10, modules=((2, 60),), rooms=frozenset({101})
        ),
        _assignment(
            3,
            classes=(12,),
            teacher=3,
            subject=10,
            modules=((3, 60),),
            rooms=frozenset({102}),
        ),
        # Teacher 3 also teaches in building 2; marks exist only in building 1.
        _assignment(
            4,
            classes=(13,),
            teacher=3,
            subject=10,
            modules=((4, 60),),
            rooms=frozenset({101}),
        ),
    )
    snapshot, periods = _building_school(assignments)
    return snapshot, periods, assignments


def _limit_engine_school():
    periods = tuple(
        _slot(offset, start, building)
        for offset in (0, 1)
        for building, starts in ((B1, B1_STARTS[:1]), (B2, B2_STARTS[:2]))
        for start in starts
    )
    teacher3_blocked = tuple(
        Unavailability(UnavailableResource.TEACHER, 3, row)
        for row in periods
        if (row.building_id == B2 and row.school_date == day(0))
        or (row.building_id == B1 and row.school_date == day(1))
    )
    assignments = (
        _assignment(
            1, classes=(10,), teacher=1, subject=10, modules=((1, 60),), rooms=frozenset({100})
        ),
        _assignment(
            2, classes=(11,), teacher=2, subject=10, modules=((2, 60),), rooms=frozenset({101})
        ),
        _assignment(
            3, classes=(12,), teacher=3, subject=10, modules=((3, 60),), rooms=frozenset({102})
        ),
        _assignment(
            4, classes=(13,), teacher=3, subject=10, modules=((4, 60),), rooms=frozenset({104})
        ),
    )
    snapshot = _snapshot(
        assignments,
        periods,
        unavailable=teacher3_blocked,
        class_building_ids={10: B1, 11: B2, 12: B1, 13: B2},
        room_building={100: B1, 101: B2, 102: B1, 104: B2},
        building_grid={B1: B1, B2: B2},
    )
    return snapshot, periods, assignments


def _limit_peak(candidate, snapshot, subject_id: int, days) -> int:
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    events = []
    for lesson in candidate.lessons:
        if lesson.period.school_date not in days:
            continue
        if assignments[lesson.assignment_id].subject_id != subject_id:
            continue
        events.append((lesson.period.start_utc, 1))
        events.append((lesson.period.end_utc, -1))
    active = peak = 0
    for _moment, delta in sorted(events, key=lambda row: (row[0], row[1])):
        active += delta
        peak = max(peak, active)
    return peak


def test_f4_r23_r44_limit_holds_in_constructors_and_exact_model():
    plain, periods, _assignments = _limit_engine_school()
    limit_days = (day(0), day(1))
    limited = replace(
        plain,
        school_rules=SchoolRuleSet(
            simultaneous_limits=(SimultaneousLimit((1, 2, 3, 4), limit_days, 2),)
        ),
    )

    plain_peaks = []
    for build in (_construct_with_rules, _recover_with_rules):
        candidate = build(limited, periods)
        assert not candidate.unplaced
        assert sum(row.period.duration_minutes for row in candidate.lessons) == 240
        assert _limit_peak(candidate, limited, 10, limit_days) <= 2
        plain_candidate = build(plain, periods)
        assert sum(row.period.duration_minutes for row in plain_candidate.lessons) == 240
        plain_peaks.append(_limit_peak(plain_candidate, plain, 10, limit_days))
    assert all(peak > 2 for peak in plain_peaks), plain_peaks
    for snapshot in (limited, plain):
        candidate = _optimal_with_rules(snapshot, periods)
        assert sum(row.period.duration_minutes for row in candidate.lessons) == 240
        peak = _limit_peak(candidate, snapshot, 10, limit_days)
        assert (peak <= 2) if snapshot == limited else (peak > 2), peak


def _limit_rule(maximum: int = 2) -> SchoolRule:
    return _rule(
        RuleKind.MAX_SIMULTANEOUS,
        subjects=(10,),
        params={"max_teachers": maximum},
        dates=(day(0),),
        identity=11,
    )


def test_f4_r23_simultaneous_limit_refuses_three_teachers_across_buildings():
    snapshot, periods, assignments = _three_teacher_building_school()
    names = {(TargetKind.SUBJECT, 10): "Matemática"}
    target, _effects = _with_rules(snapshot, periods, _limit_rule(2), names=names)
    translated = target.school_rules

    (limit,) = translated.simultaneous_limits
    assert (limit.assignment_ids, limit.days, limit.maximum) == (
        (1, 2, 3, 4),
        (day(0),),
        2,
    )
    assert limit.sentence == rule_sentence(_limit_rule(2), names)

    first = normalize_period(day(0), time(9), time(10), TZ, building_id=B1)
    second = normalize_period(day(0), time(8, 30), time(9, 30), TZ, building_id=B2)
    third = normalize_period(day(0), time(9), time(10), TZ, building_id=B1)
    later = normalize_period(day(0), time(10, 10), time(11, 10), TZ, building_id=B1)

    gate = SubjectGate.of(target)
    assert gate is not None
    assert gate.refuses(assignments[0], first) is False
    gate.add(1, first)
    assert gate.refuses(assignments[1], second) is False
    gate.add(2, second)
    assert gate.refuses(assignments[2], third) is True
    assert gate.refuses(assignments[2], later) is False

    extra = UnplacedModule(4, 4, 60)
    candidate = CandidateSchedule(
        lessons=(
            _lesson(assignments[0], first, 1, module_id=1),
            _lesson(assignments[1], second, 2, module_id=2),
            _lesson(assignments[2], third, 3, module_id=3),
        ),
        unplaced=(extra,),
    )
    codes = {row.code for row in validate_candidate(target, candidate).violations}
    assert ValidationViolationCode.SIMULTANEOUS_LIMIT in codes
    assert len(simultaneous_limit_violations(target, candidate.lessons)) == 1


def test_f4_r44_peak_concurrency_accepts_staggered_lessons_and_refuses_a_fourth():
    assignments = (
        _assignment(
            1, classes=(10,), teacher=1, subject=10, modules=((1, 60),), rooms=frozenset({100})
        ),
        _assignment(
            2, classes=(11,), teacher=2, subject=10, modules=((2, 60),), rooms=frozenset({101})
        ),
        _assignment(
            3, classes=(15,), teacher=4, subject=10, modules=((3, 60),), rooms=frozenset({104})
        ),
        _assignment(
            4, classes=(14,), teacher=5, subject=10, modules=((4, 60),), rooms=frozenset({103})
        ),
        _assignment(
            5, classes=(12,), teacher=3, subject=10, modules=((5, 60),), rooms=frozenset({102})
        ),
        _assignment(
            6, classes=(13,), teacher=3, subject=10, modules=((6, 60),), rooms=frozenset({101})
        ),
    )
    snapshot, periods = _building_school(assignments)
    target, _effects = _with_rules(snapshot, periods, _limit_rule(2))
    gate = SubjectGate.of(target)
    assert gate is not None

    p1 = normalize_period(day(0), time(9), time(10), TZ, building_id=B1)
    p2 = normalize_period(day(0), time(8, 30), time(9, 30), TZ, building_id=B2)
    p3 = normalize_period(day(0), time(9, 40), time(10, 40), TZ, building_id=B2)
    p4 = normalize_period(day(0), time(9), time(10), TZ, building_id=B1)

    for index, when in ((0, p1), (1, p2), (2, p3)):
        assert gate.refuses(assignments[index], when) is False
        gate.add(assignments[index].assignment_id, when)
    assert gate.refuses(assignments[3], p4) is True

    def candidate_for(rows) -> CandidateSchedule:
        used = {row.assignment_id for row in rows}
        return CandidateSchedule(
            lessons=tuple(rows),
            unplaced=tuple(
                UnplacedModule(
                    assignment.assignment_id,
                    assignment.modules[0].module_id,
                    60,
                )
                for assignment in assignments
                if assignment.assignment_id not in used
            ),
        )

    first_three = (
        _lesson(assignments[0], p1, 1, module_id=1),
        _lesson(assignments[1], p2, 2, module_id=2),
        _lesson(assignments[2], p3, 3, module_id=3),
    )
    assert ValidationViolationCode.SIMULTANEOUS_LIMIT not in {
        row.code for row in validate_candidate(target, candidate_for(first_three)).violations
    }
    four = (*first_three, _lesson(assignments[3], p4, 4, module_id=4))
    assert ValidationViolationCode.SIMULTANEOUS_LIMIT in {
        row.code for row in validate_candidate(target, candidate_for(four)).violations
    }


def _staggered_limit_school():
    """Two staggered buildings and one shared teacher marked one building a day."""
    periods = tuple(
        _slot(offset, start, building)
        for offset in (0, 1)
        for building, starts in ((B1, B1_STARTS[:2]), (B2, B2_STARTS[:2]))
        for start in starts
    )
    teacher3_blocked = tuple(
        Unavailability(UnavailableResource.TEACHER, 3, row)
        for row in periods
        if (row.building_id == B2 and row.school_date == day(0))
        or (row.building_id == B1 and row.school_date == day(1))
    )
    assignments = (
        _assignment(
            1, classes=(10,), teacher=1, subject=10, modules=((1, 60),), rooms=frozenset({100})
        ),
        _assignment(
            2, classes=(11,), teacher=2, subject=10, modules=((2, 60),), rooms=frozenset({101})
        ),
        _assignment(
            3, classes=(12,), teacher=3, subject=10, modules=((3, 60),), rooms=frozenset({102})
        ),
        _assignment(
            4, classes=(13,), teacher=3, subject=10, modules=((4, 60),), rooms=frozenset({104})
        ),
    )
    snapshot = _snapshot(
        assignments,
        periods,
        unavailable=teacher3_blocked,
        class_building_ids={10: B1, 11: B2, 12: B1, 13: B2},
        room_building={100: B1, 101: B2, 102: B1, 104: B2},
        building_grid={B1: B1, B2: B2},
    )
    return snapshot, periods


def test_the_staggered_building_limit_changes_the_hours_in_every_engine():
    plain, periods = _staggered_limit_school()
    limit_days = (day(0), day(1))
    limited = replace(
        plain,
        school_rules=SchoolRuleSet(
            simultaneous_limits=(SimultaneousLimit((1, 2, 3, 4), limit_days, 1),)
        ),
    )
    gate = SubjectGate.of(limited)
    assert gate is not None
    first = normalize_period(day(0), time(9), time(10), TZ, building_id=B1)
    overlapping = normalize_period(day(0), time(8, 30), time(9, 30), TZ, building_id=B2)
    later = normalize_period(day(0), time(10, 10), time(11, 10), TZ, building_id=B1)
    assert gate.refuses(plain.assignments[0], first) is False
    gate.add(1, first)
    assert gate.refuses(plain.assignments[1], overlapping) is True
    assert gate.refuses(plain.assignments[2], later) is False

    for name, build in (
        ("annual", _construct_with_rules),
        ("recovery", _recover_with_rules),
        ("placement", _optimal_with_rules),
    ):
        plain_candidate = build(plain, periods)
        limited_candidate = build(limited, periods)
        assert _placed_minutes(limited, limited_candidate) == 240, name
        assert _placed_minutes(plain, plain_candidate) == 240, name
        assert _positions(limited_candidate) != _positions(plain_candidate), name
        assert _limit_peak(plain_candidate, plain, 10, limit_days) > 1, name
        assert _limit_peak(limited_candidate, limited, 10, limit_days) <= 1, name


def test_a_joint_lesson_alone_counts_once_against_a_limit_of_one():
    joint = _assignment(
        1,
        classes=(10, 11),
        teacher=1,
        subject=10,
        modules=((101, 60),),
        rooms=frozenset({100}),
    )
    periods = (_slot(0, time(9)), _slot(0, time(10, 10)))
    plain = _snapshot((joint,), periods)
    limited = replace(
        plain,
        school_rules=SchoolRuleSet(
            simultaneous_limits=(SimultaneousLimit((1,), (day(0),), 1, sentence="Máximo um"),)
        ),
    )
    gate = SubjectGate.of(limited)
    assert gate is not None
    assert gate.refuses(joint, periods[0]) is False

    for build in (_construct_with_rules, _recover_with_rules, _optimal_with_rules):
        candidate = build(limited, periods)
        assert not candidate.unplaced
        assert {(row.assignment_id, row.period.school_date) for row in candidate.lessons} == {
            (1, day(0))
        }
        assert _limit_peak(candidate, limited, 10, (day(0),)) == 1


def test_facts_count_for_a_limit_but_a_fact_only_excess_is_not_revalidated():
    snapshot, periods, assignments = _three_teacher_building_school()
    target, _effects = _with_rules(snapshot, periods, _limit_rule(1))
    p1 = normalize_period(day(0), time(9), time(10), TZ, building_id=B1)
    p2 = normalize_period(day(0), time(8, 30), time(9, 30), TZ, building_id=B2)
    p3 = normalize_period(day(0), time(10, 10), time(11, 10), TZ, building_id=B1)

    gate = SubjectGate.of(target)
    assert gate is not None
    gate.add(1, p1, fact=True)
    assert gate.refuses(assignments[1], p2) is True  # fact counts against the editable one
    assert gate.refuses(assignments[1], p3) is False
    gate.add(2, p2, fact=True)  # two facts overlap above maximum 1
    assert gate.refuses(assignments[2], p3) is False  # the excess is only facts elsewhere

    wider, _ = _with_rules(snapshot, periods, _limit_rule(2))
    wide_gate = SubjectGate.of(wider)
    assert wide_gate is not None
    wide_gate.add(1, p1, fact=True)
    wide_gate.add(2, p2, fact=True)
    wide_gate.add(3, p1, fact=True)  # three facts overlap above maximum 2
    overlap = normalize_period(day(0), time(8, 30), time(9), TZ, building_id=B2)
    assert wide_gate.refuses(assignments[3], overlap) is False

    facts = (
        _lesson(assignments[0], p1, 1, module_id=1),
        _lesson(assignments[1], p2, 2, module_id=2),
    )
    protected = replace(target, protected_lessons=facts)
    assert simultaneous_limit_violations(protected, facts) == []
    editable = (*facts, _lesson(assignments[2], p1, 3, module_id=3))
    assert len(simultaneous_limit_violations(protected, editable)) == 1


def test_no_lessons_with_two_held_modules_is_enforced_by_the_engine():
    assignment = _three_module_assignment()
    rules = (
        _rule(
            RuleKind.NO_LESSONS,
            subjects=(10,),
            modules=(102,),
            dates=(day(0),),
            identity=8,
        ),
        _rule(
            RuleKind.NO_LESSONS,
            subjects=(10,),
            modules=(103,),
            dates=(day(0),),
            identity=9,
        ),
    )
    names = {
        (TargetKind.SUBJECT, 10): "Matemática",
        (TargetKind.MODULE, 102): "Módulo B",
        (TargetKind.MODULE, 103): "Módulo C",
    }
    sentences = tuple(rule_sentence(rule, names) for rule in rules)
    periods = (_slot(0, time(9)), _slot(1, time(9)))
    snapshot = _snapshot((assignment,), periods, executed={1: {101: 60, 102: 60}})
    target, _effects = _with_rules(snapshot, periods, *rules, dates=[day(0), day(1)], names=names)
    assert [
        (hold.module_id, hold.days, hold.sentence) for hold in target.school_rules.module_holds
    ] == [(102, (day(0),), sentences[0]), (103, (day(0),), sentences[1])]
    for build in (_construct_with_rules, _recover_with_rules, _optimal_with_rules):
        candidate = build(target, periods)
        assert not candidate.unplaced
        assert _placed_minutes(target, candidate) == 60
        assert all(lesson.period.school_date == day(1) for lesson in candidate.lessons)
        assert _held_slice_minutes(candidate, 103, (day(0),)) == 0

    periods = (_slot(0, time(9)), _slot(0, time(10, 10)), _slot(1, time(9)))
    snapshot = _snapshot((assignment,), periods, executed={1: {101: 60}})
    target, _effects = _with_rules(snapshot, periods, *rules, dates=[day(0), day(1)], names=names)
    for build in (_construct_with_rules, _recover_with_rules):
        candidate = build(target, periods)
        assert _placed_minutes(target, candidate) == 60
        assert [(row.assignment_id, row.module_id, row.minutes) for row in candidate.unplaced] == [
            (1, 103, 60)
        ]
        assert all(lesson.period.school_date == day(1) for lesson in candidate.lessons)


# ------------------------------------------------------------------ diagnostics


def test_a_generated_hold_leaves_hours_unplaced_with_the_rule_cause():
    assignment = _two_module_assignment()
    periods = (_slot(0, time(9)), _slot(0, time(10, 10)))
    rule = _rule(
        RuleKind.NO_LESSONS,
        subjects=(10,),
        modules=(102,),
        dates=(day(0),),
        identity=7,
    )
    names = {(TargetKind.SUBJECT, 10): "Matemática", (TargetKind.MODULE, 102): "Módulo B"}
    plain = _snapshot((assignment,), periods)
    target, _effects = _with_rules(plain, periods, rule, dates=[day(0)], names=names)

    candidate = _construct_with_rules(target, periods)

    assert _placed_minutes(target, candidate) == 60
    assert [(row.assignment_id, row.module_id, row.minutes) for row in candidate.unplaced] == [
        (1, 102, 60)
    ]
    assert unplaced_cause_map(target, candidate, periods) == {(1, 102): DiagnosisCode.SCHOOL_RULE}
    assert unplaced_rule_sentences(target, candidate, periods) == {
        (1, 102): rule_sentence(rule, names)
    }


def test_a_refused_hour_names_the_rule_sentence_in_the_unplaced_cause():
    assignment = _three_module_assignment()
    periods = tuple(_slot(offset, time(9)) for offset in range(4))
    held_days = tuple(day(offset) for offset in range(4))
    rules = SchoolRuleSet(
        module_holds=(ModuleHold(1, 102, held_days, sentence="Zero horas do módulo B"),)
    )
    snapshot = _snapshot((assignment,), periods, rules=rules)
    lesson = ScheduledLesson(
        1,
        1,
        periods[0],
        100,
        60,
        (ModuleSlice(1, 101, 0, 60),),
    )
    candidate = CandidateSchedule(lessons=(lesson,), unplaced=(UnplacedModule(1, 102, 120),))

    causes = unplaced_cause_map(snapshot, candidate, periods)
    assert causes[(1, 102)] is DiagnosisCode.SCHOOL_RULE
    assert unplaced_rule_sentences(snapshot, candidate, periods) == {
        (1, 102): "Zero horas do módulo B"
    }


# ------------------------------------------------------------------ serialization and R42


def test_f4_r42_no_new_rules_and_the_legacy_digest_does_not_move():
    assert SchoolRuleSet.of((), None, (), (), None) is None
    assert SchoolRuleSet.of((), None, (), (), None, (), ()) is None

    period = normalize_period(date(2026, 9, 21), time(9), time(10), "UTC")
    rules = SchoolRuleSet(
        assignment_blocks=(AssignmentBlock(7, period),),
        teacher_limits=(
            TeacherWeekLimit(
                4,
                (date(2026, 9, 21),),
                (10, 11),
                60,
                120,
                3,
                rule_id=5,
                sentence="ignored by the digest",
            ),
        ),
        role_margins=(RoleMarginDay(4, date(2026, 9, 21), 75),),
    )
    # Literal digest computed on the parent commit for the same value.
    assert rules.cache_text() == (
        "68975a6ebc38a8f06e0694874d6429c82e2bd399cf1ccc7e241f0e4dcd61dd53"
    )
    assert "module_holds" not in rules.to_dict()
    assert "simultaneous_limits" not in rules.to_dict()


def _r42_small_school(seed: int):
    draw = random.Random(seed)
    hours = {
        1: [(SHARED, draw.randint(4, 10)), (OWN, draw.randint(4, 14))],
        2: [(SHARED, draw.randint(2, 6))],
    }
    return _class_hour_school(
        hours,
        None,
        weeks=2,
        origin=draw.choice((MONDAY, WEDNESDAY)),
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
    )


@pytest.mark.parametrize(
    ("seed", "digest"),
    [
        (1, "9b6fdd3dd4841af9ea922298c5cfcf35d97a67575ffdb0dc3a63746ba59762d9"),
        (2, "9b5e5a5d126acf75bae88584708fd5c752ff6c9c05a9d7c62550acda3aad25ad"),
        (3, "36f13c441a3a64fdb8233ecc9cb858007b9cf91b1af092267a3ceef2704ccad9"),
        (4, "ed68265b71117ec4a1260e8e58d27a83a0a6c844869323edd469d0c2c751b38a"),
        (5, "c83d1d7894b0bd828fde30acc7ae74213f769ea990d80f6135ba8be8620d4f8b"),
    ],
)
def test_f4_r42_small_schools_without_subject_rules_keep_the_parent_digest(seed, digest):
    snapshot, periods = _r42_small_school(seed)
    candidate = construct_schedule(snapshot, periods, deadline=monotonic() + 60)
    assert candidate is not None
    assert candidate_digest(candidate) == digest


@pytest.mark.parametrize("seed", range(1, 21))
def test_seeded_small_schools_with_a_non_binding_rule_keep_their_hours(seed):
    plain, periods = _r42_small_school(seed)
    assignment = plain.assignments[0]
    rules = SchoolRuleSet(
        module_holds=(
            ModuleHold(assignment.assignment_id, assignment.modules[0].module_id, (day(100),)),
        ),
        simultaneous_limits=(
            SimultaneousLimit(
                tuple(row.assignment_id for row in plain.assignments),
                tuple(day(offset) for offset in range(14)),
                50,
            ),
        ),
    )
    ruled = replace(plain, school_rules=rules)

    plain_candidate = construct_schedule(plain, periods, deadline=monotonic() + 60)
    ruled_candidate = construct_schedule(ruled, periods, deadline=monotonic() + 60)

    assert plain_candidate is not None and ruled_candidate is not None
    assert validate_candidate(ruled, ruled_candidate).valid
    assert _placed_minutes(ruled, ruled_candidate) == _placed_minutes(plain, plain_candidate)
    assert len(ruled_candidate.unplaced) == len(plain_candidate.unplaced)


def test_new_primitives_survive_serialization_are_sorted_and_collapse_duplicates():
    first = ModuleHold(1, 102, (day(1), day(0)), rule_id=2, sentence="b")
    duplicate = ModuleHold(1, 102, (day(0), day(1)), rule_id=9, sentence="other")
    second = ModuleHold(1, 101, (day(0),), rule_id=1, sentence="a")
    limit = SimultaneousLimit((3, 1), (day(1), day(0)), 2, rule_id=4, sentence="limit")
    duplicate_limit = SimultaneousLimit((1, 3), (day(0), day(1)), 2, rule_id=8)
    rules = SchoolRuleSet(
        module_holds=(first, duplicate, second),
        simultaneous_limits=(limit, duplicate_limit),
    )

    assert rules.module_holds == (
        second,
        ModuleHold(1, 102, (day(0), day(1)), rule_id=2, sentence="b"),
    )
    assert rules.simultaneous_limits == (
        SimultaneousLimit((1, 3), (day(0), day(1)), 2, rule_id=4, sentence="limit"),
    )
    data = rules.to_dict()
    restored = SchoolRuleSet.from_dict(data)
    # Sentences and rule ids are diagnostic only; the compared value survives.
    assert restored == rules
    assert len(data["module_holds"]) == 2
    assert len(data["simultaneous_limits"]) == 1
    assert rules.cache_text() != SchoolRuleSet().cache_text()


# ------------------------------------------------------------------ seeded brute force


def _module_ranges(assignment: Assignment) -> dict[int, tuple[int, int]]:
    ranges = {}
    cursor = 0
    for module in sorted(assignment.modules, key=lambda row: row.sequence):
        ranges[module.module_id] = (cursor, cursor + module.required_minutes)
        cursor += module.required_minutes
    return ranges


def _naive_hold(snapshot, assignment, editable, holds) -> bool:
    ranges = _module_ranges(assignment)
    base = sum(snapshot.executed_for(assignment.assignment_id).values()) + sum(
        row.credit_minutes
        for row in snapshot.protected_lessons
        if row.assignment_id == assignment.assignment_id
    )
    cursor = base
    for period in sorted(editable, key=lambda row: (row.school_date, row.start_utc)):
        low, high = cursor, cursor + period.duration_minutes
        for hold in holds:
            if hold.assignment_id != assignment.assignment_id:
                continue
            if period.school_date not in hold.days:
                continue
            start, end = ranges[hold.module_id]
            if low < end and start < high:
                return True
        cursor = high
    return False


def _naive_limit(snapshot, assignment, limit, existing, added) -> bool:
    if assignment.assignment_id not in limit.assignment_ids:
        return False
    existing_intervals = [
        (row.start_utc, row.end_utc)
        for identity, rows in existing.items()
        if identity in limit.assignment_ids
        for row in rows
        if row.school_date in limit.days
    ]
    added = [row for row in added if row.school_date in limit.days]
    if not added:
        return False
    instants = {row.start_utc for row in added} | {
        start
        for start, _end in existing_intervals
        if any(row.start_utc <= start < row.end_utc for row in added)
    }
    for instant in instants:
        if not any(row.start_utc <= instant < row.end_utc for row in added):
            continue
        count = sum(1 for start, end in existing_intervals if start <= instant < end)
        count += sum(1 for row in added if row.start_utc <= instant < row.end_utc)
        if count > limit.maximum:
            return True
    return False


def _naive_refuses(snapshot, assignment, rules, model, period, pending, pending_facts=False):
    hold = _naive_hold(
        snapshot,
        assignment,
        [*model["editable"][assignment.assignment_id], period, *pending],
        rules.module_holds,
    )
    if hold:
        return True
    added = [period, *pending]
    for limit in rules.simultaneous_limits:
        existing = {
            identity: [*model["editable"][identity], *model["facts"][identity]]
            for identity in limit.assignment_ids
        }
        if _naive_limit(snapshot, assignment, limit, existing, added):
            return True
    return False


@pytest.mark.parametrize("seed", [11, 12, 13])
def test_indexed_subject_gate_matches_the_full_walk_on_random_years(seed):
    draw = random.Random(seed)
    periods = tuple(
        _slot(offset, start)
        for offset in range(15)
        for start in (time(9), time(10, 10), time(11, 20))
    )
    assignments = tuple(
        _assignment(
            identity,
            classes=(10 + identity,),
            teacher=identity,
            subject=10,
            modules=tuple(
                (identity * 10 + index, draw.choice((30, 60, 90)))
                for index in range(1, draw.randint(2, 4) + 1)
            ),
        )
        for identity in (1, 2, 3, 4)
    )
    executed = {}
    for assignment in assignments:
        done = {}
        remaining = draw.choice((0, 30, 60, 100))
        for module in assignment.modules:
            take = min(remaining, module.required_minutes)
            if take:
                done[module.module_id] = take
                remaining -= take
        executed[assignment.assignment_id] = done
    holds = tuple(
        ModuleHold(
            assignment.assignment_id,
            module.module_id,
            tuple(sorted({day(draw.randrange(15)) for _ in range(draw.randint(0, 5))})),
            sentence="hold",
        )
        for assignment in assignments
        for module in assignment.modules
        if draw.random() < 0.6
    )
    limits = tuple(
        SimultaneousLimit(
            tuple(assignment.assignment_id for assignment in assignments),
            tuple(day(offset) for offset in range(15)),
            draw.randint(1, 3),
            sentence="limit",
        )
        for _ in range(2)
    )
    rules = SchoolRuleSet(module_holds=holds, simultaneous_limits=limits)
    snapshot = _snapshot(assignments, periods, executed=executed, rules=rules)
    gate = SubjectGate.of(snapshot)
    assert gate is not None
    model = {"editable": defaultdict(list), "facts": defaultdict(list)}
    for _ in range(180):
        assignment = draw.choice(assignments)
        identity = assignment.assignment_id
        action = draw.random()
        if action < 0.5:
            available = [
                row
                for row in periods
                if row not in model["editable"][identity] and row not in model["facts"][identity]
            ]
            if not available:
                continue
            period = draw.choice(available)
            others = [row for row in available if row is not period]
            pending = (draw.choice(others),) if others and draw.random() < 0.25 else ()
            expected = _naive_refuses(snapshot, assignment, rules, model, period, pending)
            assert gate.refuses(assignment, period, pending) is expected
            if not expected:
                gate.add(identity, period)
                model["editable"][identity].append(period)
        elif action < 0.75:
            if not model["editable"][identity]:
                continue
            period = draw.choice(model["editable"][identity])
            remaining = [row for row in model["editable"][identity] if row is not period]
            expected = _naive_hold(snapshot, assignment, remaining, rules.module_holds)
            assert gate.refuses_removal(assignment, period) is expected
            if not expected:
                gate.add(identity, period, -1)
                model["editable"][identity] = remaining
        elif action < 0.9:
            available = [
                row
                for row in periods
                if row not in model["editable"][identity] and row not in model["facts"][identity]
            ]
            if not available:
                continue
            period = draw.choice(available)
            gate.add(identity, period, fact=True)
            model["facts"][identity].append(period)
        else:
            if not model["facts"][identity]:
                continue
            period = draw.choice(model["facts"][identity])
            gate.add(identity, period, -1, fact=True)
            model["facts"][identity].remove(period)


def test_subject_gate_raises_when_a_release_was_not_booked():
    assignment = _three_module_assignment()
    periods = (_slot(0, time(9)), _slot(0, time(10, 10)))
    snapshot = _snapshot((assignment,), periods, rules=_mod_hold_rules((day(0),)))
    gate = SubjectGate.of(snapshot)
    assert gate is not None
    gate.add(1, periods[0])
    with pytest.raises(ValueError):
        gate.add(1, periods[1], -1)
    with pytest.raises(ValueError):
        gate.add(1, periods[0], -1, fact=True)
    gate.add(1, periods[0], -1)
    with pytest.raises(ValueError):
        gate.add(1, periods[0], -1)


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
def test_seeded_brute_force_matches_the_gate_for_holds_limits_and_removals(seed):
    draw = random.Random(seed)
    periods = tuple(
        _slot(offset, start)
        for offset in range(2)
        for start in (time(9), time(10, 10), time(11, 20))
    )
    assignments = tuple(
        _assignment(
            identity,
            classes=(10 + identity,),
            teacher=identity,
            subject=10,
            modules=tuple(
                (identity * 10 + index, draw.choice((30, 60, 90)))
                for index in range(1, draw.randint(2, 3) + 1)
            ),
        )
        for identity in (1, 2)
    )
    executed = {}
    for assignment in assignments:
        done = {}
        remaining = draw.choice((0, 30, 60))
        for module in assignment.modules:
            take = min(remaining, module.required_minutes)
            if take:
                done[module.module_id] = take
                remaining -= take
        executed[assignment.assignment_id] = done
    holds = tuple(
        ModuleHold(
            assignment.assignment_id,
            module.module_id,
            tuple(sorted({day(draw.randrange(2)) for _ in range(draw.randint(0, 2))})),
            sentence=f"hold-{assignment.assignment_id}-{module.module_id}",
        )
        for assignment in assignments
        for module in assignment.modules
        if draw.random() < 0.7
    )
    limit = SimultaneousLimit(
        tuple(assignment.assignment_id for assignment in assignments),
        tuple(day(offset) for offset in range(2)),
        draw.randint(1, 3),
        sentence="limit",
    )
    rules = SchoolRuleSet(module_holds=holds, simultaneous_limits=(limit,))
    snapshot = _snapshot(assignments, periods, executed=executed, rules=rules)
    gate = SubjectGate.of(snapshot)
    assert gate is not None
    model = {"editable": defaultdict(list), "facts": defaultdict(list)}

    for _ in range(30):
        assignment = draw.choice(assignments)
        identity = assignment.assignment_id
        action = draw.random()
        if action < 0.5:
            available = [
                row
                for row in periods
                if row not in model["editable"][identity] and row not in model["facts"][identity]
            ]
            if not available:
                continue
            period = draw.choice(available)
            others = [
                row
                for row in periods
                if row is not period
                and row not in model["editable"][identity]
                and row not in model["facts"][identity]
            ]
            pending = (draw.choice(others),) if others and draw.random() < 0.25 else ()
            expected = _naive_refuses(snapshot, assignment, rules, model, period, pending)
            assert gate.refuses(assignment, period, pending) is expected
            if not expected:
                gate.add(identity, period)
                model["editable"][identity].append(period)
        elif action < 0.75:
            if not model["editable"][identity]:
                continue
            period = draw.choice(model["editable"][identity])
            remaining = [row for row in model["editable"][identity] if row is not period]
            expected = _naive_hold(snapshot, assignment, remaining, rules.module_holds)
            assert gate.refuses_removal(assignment, period) is expected
            if not expected:
                gate.add(identity, period, -1)
                model["editable"][identity] = remaining
        else:
            available = [
                row
                for row in periods
                if row not in model["editable"][identity] and row not in model["facts"][identity]
            ]
            if not available:
                continue
            period = draw.choice(available)
            gate.add(identity, period, fact=True)
            model["facts"][identity].append(period)
