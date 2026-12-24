"""Share and prioritise the classes of one teacher (Phase 4 S17, W20).

The rules only order the choice among the classes of one teacher: they never make a
proposal invalid and never leave an hour out that the same school places without them.
"""

from __future__ import annotations

import random
from collections import defaultdict
from dataclasses import replace
from datetime import date, timedelta
from time import monotonic
from types import SimpleNamespace

import pytest
from ortools.sat.python import cp_model

from app.scheduler.domain.candidate import (
    CandidateSchedule,
    SchedulingStrategy,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import validate_candidate
from app.scheduler.domain.class_order import ClassTurns, balance_excess
from app.scheduler.domain.priorities import CRITERION_KEYS, PriorityWeights
from app.scheduler.domain.role_capacity import iso_week_of
from app.scheduler.domain.rule_primitives import ClassHourRules, ClassOrder, SchoolRuleSet
from app.scheduler.domain.school_rules import (
    RuleKind,
    RuleStrength,
    RuleTarget,
    SchoolRule,
    TargetKind,
)
from app.scheduler.infrastructure import constructive, recovery_construction
from app.scheduler.infrastructure.annual_model import (
    _add_quota_variables,
    _quota_demands,
    plan_annual_quotas,
)
from app.scheduler.infrastructure.construction_support import more_hours_than_places
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.recovery_construction import construct_recovery
from app.scheduler.infrastructure.rule_translation import RuleScope, translate_rules
from tests.unit.test_scheduler_class_hours_construction_v1 import (
    MONDAY,
    OWN,
    SHARED,
    TZ,
    _school,
)

THURSDAY = MONDAY + timedelta(days=3)


def _rule(
    kind: RuleKind, classes, *, teachers=(SHARED,), difference=None, identity=1, **when
) -> SchoolRule:
    targets = tuple(RuleTarget(TargetKind.TEACHER, row) for row in teachers) + tuple(
        RuleTarget(TargetKind.CLASS, row) for row in classes
    )
    return SchoolRule(
        kind,
        targets,
        len(targets),
        strength=RuleStrength.PREFERENCE,
        params={} if difference is None else {"max_difference_minutes": difference},
        id=identity,
        **when,
    )


def _balance(classes, difference=60, **kwargs) -> SchoolRule:
    return _rule(RuleKind.BALANCE_CLASSES, classes, difference=difference, **kwargs)


def _priority(classes, **kwargs) -> SchoolRule:
    return _rule(RuleKind.PRIORITY_CLASSES, classes, **kwargs)


def _with(snapshot, periods, *rules):
    scope = RuleScope(
        timezone_name=TZ,
        dates=tuple(sorted({row.school_date for row in periods})),
        assignments=snapshot.assignments,
        building_on=snapshot.class_building_on,
        has_buildings=True,
    )
    return replace(snapshot, school_rules=translate_rules(rules, scope).school_rules)


def _constructive(snapshot, periods, weights=None) -> CandidateSchedule:
    candidate = construct_schedule(
        snapshot, periods, weights=weights, allow_partial=True, deadline=monotonic() + 120
    )
    assert candidate is not None
    return _valid(snapshot, candidate)


def _recovery(snapshot, periods, weights=None) -> CandidateSchedule:
    updated = replace(snapshot, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY)
    candidate = construct_recovery(
        updated, periods, weights=weights, allow_partial=True, deadline=monotonic() + 120
    )
    assert candidate is not None
    return _valid(updated, candidate)


def _valid(snapshot, candidate) -> CandidateSchedule:
    report = validate_candidate(snapshot, candidate)
    assert report.valid, [row.message for row in report.violations[:5]]
    return candidate


ROUTES = pytest.mark.parametrize(
    "build", [_constructive, _recovery], ids=["constructive", "recovery"]
)


def _by_week(snapshot, candidate) -> dict[tuple, dict[int, int]]:
    """``{iso week: {class: minutes}}``; a joint lesson counts for each class."""
    weeks: dict = defaultdict(lambda: defaultdict(int))
    for lesson in candidate.lessons:
        for class_id in snapshot.assignment_for(lesson.assignment_id).class_ids:
            weeks[iso_week_of(lesson.period.school_date)][class_id] += (
                lesson.period.duration_minutes
            )
    return weeks


def _placed(candidate) -> int:
    return sum(row.credit_minutes for row in candidate.lessons)


def _spread_while_both_have_hours(snapshot, candidate, classes) -> list[int]:
    """Widest weekly difference of each week after which every class still has hours."""
    total = {
        row.class_ids[0]: sum(module.required_minutes for module in row.modules)
        for row in snapshot.assignments
        if len(row.class_ids) == 1
    }
    given: dict[int, int] = defaultdict(int)
    spreads = []
    for _week, minutes in sorted(_by_week(snapshot, candidate).items()):
        for class_id in classes:
            given[class_id] += minutes[class_id]
        if any(given[class_id] >= total[class_id] for class_id in classes):
            break
        values = [minutes[class_id] for class_id in classes]
        spreads.append(max(values) - min(values))
    return spreads


@ROUTES
def test_balance_keeps_the_weekly_difference(build) -> None:
    snapshot, periods = _school({1: [(SHARED, 80)], 3: [(SHARED, 40)]}, None, weeks=5)
    ruled = _with(snapshot, periods, _balance((1, 3)))

    candidate = build(ruled, periods)
    plain = build(snapshot, periods)

    spreads = _spread_while_both_have_hours(ruled, candidate, (1, 3))
    assert spreads and max(spreads) <= 60
    assert max(_spread_while_both_have_hours(snapshot, plain, (1, 3))) > 60
    assert _placed(candidate) >= _placed(plain)


@ROUTES
def test_priority_gives_the_hours_of_its_class_first(build) -> None:
    snapshot, periods = _school({1: [(SHARED, 40)], 3: [(SHARED, 40)]}, None, weeks=4)
    ruled = _with(snapshot, periods, _priority((3,)))

    def last_day(candidate, class_id) -> date:
        return max(
            row.period.school_date
            for row in candidate.lessons
            if row.assignment_id // 100 == class_id
        )

    candidate = build(ruled, periods)
    plain = build(snapshot, periods)

    def first_week(snap, built) -> int:
        return min(_by_week(snap, built).items())[1][3]

    assert last_day(candidate, 3) < last_day(candidate, 1)
    assert first_week(ruled, candidate) > first_week(snapshot, plain)
    assert _placed(candidate) >= _placed(plain)


def _only_on(snapshot, periods, class_id: int, weekdays: set[int]):
    closed = tuple(
        Unavailability(UnavailableResource.CLASS, class_id, row)
        for row in periods
        if row.school_date.weekday() not in weekdays
    )
    return replace(snapshot, unavailable=(*snapshot.unavailable, *closed))


@ROUTES
@pytest.mark.parametrize("kind", ["priority", "balance"])
def test_a_class_with_few_days_keeps_every_hour(build, kind) -> None:
    snapshot, periods = _school({1: [(SHARED, 60)], 3: [(SHARED, 32)]}, None, weeks=3)
    snapshot = _only_on(snapshot, periods, 3, {3, 4})
    rule = _priority((1,)) if kind == "priority" else _balance((1, 3), 0)

    candidate = build(_with(snapshot, periods, rule), periods)

    assert _placed(candidate) >= _placed(build(snapshot, periods))


def _random_school(seed: int):
    random_ = random.Random(seed)
    weeks = random_.randint(2, 3)
    classes = (1, 2, 3)[: random_.randint(2, 3)]
    hours = {
        class_id: [(SHARED, random_.randint(8, 16) * weeks)]
        + ([(OWN, random_.randint(4, 12) * weeks)] if random_.random() < 0.5 else [])
        for class_id in classes
    }
    snapshot, periods = _school(hours, None, weeks=weeks)
    if random_.random() < 0.6:
        closed = random_.choice(classes)
        snapshot = _only_on(snapshot, periods, closed, set(random_.sample(range(5), 3)))
    rules = []
    if random_.random() < 0.6:
        rules.append(_balance(classes, random_.choice((0, 60, 180))))
    if not rules or random_.random() < 0.4:
        rules.append(_priority((random_.choice(classes),), identity=2))
    return snapshot, periods, rules


WEIGHTS = pytest.mark.parametrize(
    "weights",
    [None, PriorityWeights({key: 2 for key in CRITERION_KEYS})],
    ids=["unweighted", "weighted"],
)


@ROUTES
@WEIGHTS
def test_random_schools_that_fit_never_lose_minutes(build, weights) -> None:
    lost = {}
    # 41, 70 and 100 lose hours when the school is built only with the order.
    # Weighted construction is several times slower, so it takes fewer seeds (under 60 s).
    for seed in (*range(30 if weights is None else 10), 41, 70, 100):
        snapshot, periods, rules = _random_school(seed)
        ruled_snapshot = _with(snapshot, periods, *rules)
        plain = _placed(build(snapshot, periods, weights))
        ruled = _placed(build(ruled_snapshot, periods, weights))
        # A school with more hours than places is built once: only validity holds there.
        if ruled < plain and not more_hours_than_places(ruled_snapshot, periods):
            lost[seed] = (ruled, plain)

    assert not lost, lost


@pytest.mark.parametrize(
    ("build", "module"),
    [(_constructive, constructive), (_recovery, recovery_construction)],
    ids=["constructive", "recovery"],
)
@WEIGHTS
def test_a_school_with_more_hours_than_places_is_built_once(
    build, module, weights, monkeypatch
) -> None:
    snapshot, periods = _school({1: [(SHARED, 60)], 3: [(SHARED, 60)]}, None, weeks=2)
    ruled = _with(snapshot, periods, _priority((3,)))
    plain = build(snapshot, periods, weights)
    calls = []
    passes = module._construct_passes
    monkeypatch.setattr(
        module, "_construct_passes", lambda *a, **k: calls.append(1) or passes(*a, **k)
    )

    candidate = build(ruled, periods, weights)

    def of_class_three(built) -> int:
        return sum(week.get(3, 0) for week in _by_week(snapshot, built).values())

    assert candidate.unplaced
    assert len(calls) == 1
    assert of_class_three(candidate) > of_class_three(plain)


@ROUTES
def test_a_joint_lesson_is_shared_class_by_class(build) -> None:
    snapshot, periods = _school(
        {1: [(SHARED, 20)], 3: [(SHARED, 40)], 4: [(SHARED, 40)]}, None, weeks=5
    )
    joint = replace(
        snapshot.assignments[0],
        class_ids=(1, 4),
        eligible_room_ids=frozenset({301}),
    )
    others = tuple(row for row in snapshot.assignments[1:] if row.class_ids != (4,))
    snapshot = replace(snapshot, assignments=(joint, *others))
    ruled = _with(snapshot, periods, _balance((1, 3, 4)))

    candidate = build(ruled, periods)

    weeks = sorted(_by_week(ruled, candidate).items())
    first = weeks[0][1]
    # Class 3 keeps pace with each class of the joint lesson, not with their sum.
    assert first[1] == first[4]
    assert abs(first[3] - first[1]) <= 60


@ROUTES
@pytest.mark.parametrize("kind", ["priority", "balance"])
def test_two_buildings_keep_every_hour(build, kind) -> None:
    snapshot, periods = _school({1: [(SHARED, 60)], 2: [(SHARED, 30)]}, None, weeks=3)
    rule = _priority((2,)) if kind == "priority" else _balance((1, 2), 120)

    candidate = build(_with(snapshot, periods, rule), periods)

    assert _placed(candidate) >= _placed(build(snapshot, periods))


@pytest.mark.xfail(
    strict=True,
    reason="The order acts inside one period; buildings with other hours never share one.",
)
@ROUTES
def test_balance_across_two_buildings(build) -> None:
    # Class 2 is in building 2 (08:30...), class 1 in building 1 (09:00...); the
    # shared teacher has availability marks in building 1 only.
    snapshot, periods = _school({1: [(SHARED, 60)], 2: [(SHARED, 30)]}, None, weeks=5)
    ruled = _with(snapshot, periods, _balance((1, 2), 120))

    candidate = build(ruled, periods)
    plain = build(snapshot, periods)

    spreads = _spread_while_both_have_hours(ruled, candidate, (1, 2))
    assert spreads and max(spreads) <= 120
    assert _placed(candidate) >= _placed(plain)


def test_a_rule_counts_only_on_its_days() -> None:
    snapshot, periods = _school({1: [(SHARED, 10)], 3: [(SHARED, 10)]}, None, weeks=2)
    rule = _priority((3,), weekdays=(3,), ends_on=THURSDAY)

    turns = ClassTurns.of(_with(snapshot, periods, rule).school_rules)

    assert turns.rank(SHARED, (1,), THURSDAY, 60) == (0, 1)
    assert turns.rank(SHARED, (3,), THURSDAY, 60) == (0, 0)
    assert turns.rank(SHARED, (1,), MONDAY, 60) == (0, 0)
    assert turns.rank(SHARED, (1,), THURSDAY + timedelta(days=7), 60) == (0, 0)
    assert turns.rank(OWN, (1,), THURSDAY, 60) == (0, 0)


def test_without_these_rules_the_rule_set_keeps_its_form() -> None:
    hours = ClassHourRules(max_week_minutes=2100)
    plain = SchoolRuleSet.of((), hours)

    assert ClassTurns.of(plain) is None
    assert ClassTurns.of(None) is None
    assert SchoolRuleSet.of(()) is None
    assert "class_orders" not in plain.to_dict()
    assert plain.cache_text() == SchoolRuleSet((), hours).cache_text()
    ordered = SchoolRuleSet.of((), hours, class_orders=(ClassOrder(1, (1, 2), (MONDAY,)),))
    assert ordered.cache_text() != plain.cache_text()


def test_round_trip_and_duplicates_count_once() -> None:
    balance = ClassOrder(1, (3, 1), (THURSDAY, MONDAY), 60, rule_id=1)
    again = replace(balance, class_ids=(1, 3, 3), rule_id=2)
    priority = ClassOrder(1, (1, 3), (MONDAY,), rule_id=3)
    rules = SchoolRuleSet.of((), class_orders=(balance, again, priority))

    assert len(rules.class_orders) == 2
    assert rules.class_orders[1] == balance
    assert SchoolRuleSet.from_dict(rules.to_dict()) == rules
    assert SchoolRuleSet.from_dict(rules.to_dict()).cache_text() == rules.cache_text()


@pytest.mark.parametrize("seed", range(20))
def test_rank_matches_a_recount_from_the_lessons(seed) -> None:
    random_ = random.Random(seed)
    classes = (1, 2, 3)
    days = [MONDAY + timedelta(days=offset) for offset in range(14)]
    order = ClassOrder(
        1,
        tuple(random_.sample(classes, random_.randint(2, 3))),
        tuple(random_.sample(days, random_.randint(3, 14))),
        random_.choice((0, 30, 60, 180)),
    )
    priority = ClassOrder(1, (random_.choice(classes),), tuple(random_.sample(days, 5)))
    turns = ClassTurns.of(SchoolRuleSet.of((), class_orders=(order, priority)))
    lessons = []
    for _ in range(random_.randint(0, 30)):
        row = (
            tuple(random_.sample(classes, random_.choice((1, 1, 2)))),
            random_.choice(days),
            random_.choice((45, 60, 90)),
        )
        lessons.append(row)
        turns.add(1, *row)
    # One lesson leaves again, as an update releases it.
    if lessons:
        turns.add(1, *lessons.pop(), -1)

    class_ids = tuple(random_.sample(classes, random_.choice((1, 2))))
    day, minutes = random_.choice(days), 60
    above = 0
    if day in order.days:
        week = iso_week_of(day)
        after = {
            class_id: sum(
                length
                for taught, when, length in [*lessons, (class_ids, day, minutes)]
                if class_id in taught and when in order.days and iso_week_of(when) == week
            )
            for class_id in order.class_ids
        }
        above = sum(
            max(
                0,
                after[class_id]
                - min(value for other, value in after.items() if other != class_id)
                - order.max_difference_minutes,
            )
            for class_id in class_ids
            if class_id in after
        )
    behind = int(day in priority.days and not set(priority.class_ids) & set(class_ids))

    assert turns.rank(1, class_ids, day, minutes) == (above, behind)


def _excess_of(snapshot, rules, distribution) -> int:
    """The domain measure on a quota plan: one synthetic lesson per weekly quota."""
    turns = ClassTurns.of(rules)
    for (identity, week, duration), count in distribution.counts.items():
        row = snapshot.assignment_for(identity)
        day = MONDAY + timedelta(weeks=week)
        turns.add(row.teacher_id, row.class_ids, day, duration * count)
    return sum(turns.excess().values())


def test_the_annual_plan_shares_the_weeks_without_a_later_end_or_more_waste() -> None:
    snapshot, periods = _school({1: [(SHARED, 60)], 3: [(SHARED, 30)]}, None, weeks=4)
    ruled = _with(snapshot, periods, _balance((1, 3), 60))

    plain = plan_annual_quotas(snapshot, periods, time_limit_seconds=30.0)
    plan = plan_annual_quotas(ruled, periods, time_limit_seconds=30.0)

    assert plan.latest_week <= plain.latest_week
    assert plan.waste_minutes <= plain.waste_minutes
    assert _excess_of(ruled, ruled.school_rules, plan.distribution) <= _excess_of(
        ruled, ruled.school_rules, plain.distribution
    )


@pytest.mark.parametrize("seed", range(12))
def test_the_annual_cost_is_the_domain_measure(seed) -> None:
    snapshot, periods, _rules = _random_school(seed)
    classes = tuple(sorted({row.class_ids[0] for row in snapshot.assignments}))
    ruled = _with(snapshot, periods, _balance(classes, 60))
    model = cp_model.CpModel()
    demands = _quota_demands(ruled, periods, monotonic() + 60, monotonic())
    variables = _add_quota_variables(model, demands, monotonic() + 60, monotonic(), ruled)
    quotas, order_cost = variables[0], variables[-1]
    model.Minimize(sum(order_cost))
    solver = cp_model.CpSolver()

    assert solver.Solve(model) == cp_model.OPTIMAL
    counts = {key: solver.Value(variable) for key, variable in quotas.items()}
    distribution = SimpleNamespace(counts=counts)
    assert solver.ObjectiveValue() == _excess_of(ruled, ruled.school_rules, distribution)


def test_balance_excess_reads_a_finished_timetable() -> None:
    snapshot, periods = _school({1: [(SHARED, 20)], 3: [(SHARED, 20)]}, None, weeks=2)
    ruled = _with(snapshot, periods, _balance((1, 3), 0))
    candidate = _constructive(ruled, periods)
    assignments = {row.assignment_id: row for row in ruled.assignments}

    result = balance_excess(ruled.school_rules, candidate.lessons, assignments)

    weeks = _by_week(ruled, candidate)
    assert result == {(0, week): abs(minutes[1] - minutes[3]) for week, minutes in weeks.items()}
    assert balance_excess(snapshot.school_rules, candidate.lessons, assignments) == {}
