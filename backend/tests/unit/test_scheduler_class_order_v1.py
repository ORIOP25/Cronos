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

from app.scheduler.domain.block_shape import AssignmentShape, BlockRules
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    SchedulingStrategy,
    TeacherPresenceRule,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import validate_candidate
from app.scheduler.domain.class_order import ClassTurns
from app.scheduler.domain.priorities import CRITERION_KEYS, PriorityWeights
from app.scheduler.domain.projection import ModuleRequirement
from app.scheduler.domain.role_capacity import iso_week_of
from app.scheduler.domain.rule_primitives import ClassHourRules, ClassOrder, SchoolRuleSet
from app.scheduler.domain.school_rules import (
    RuleKind,
    RuleStrength,
    RuleTarget,
    SchoolRule,
    TargetKind,
)
from app.scheduler.domain.serialization import candidate_digest
from app.scheduler.infrastructure import annual_model, constructive, recovery_construction
from app.scheduler.infrastructure.annual_model import (
    _add_quota_variables,
    _quota_demands,
    plan_annual_quotas,
)
from app.scheduler.infrastructure.construction_support import (
    _reached_by_an_overload,
    give_way_to_later_lessons,
    keep_every_hour,
    over_capacity,
)
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.recovery_construction import construct_recovery
from app.scheduler.infrastructure.rule_translation import RuleScope, translate_rules
from tests.unit.test_scheduler_class_hours_construction_v1 import (
    MONDAY,
    OWN,
    SHARED,
    STARTS,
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
        if ruled < plain and not over_capacity(ruled_snapshot, periods):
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


@ROUTES
@pytest.mark.parametrize("first", [1, 2])
def test_priority_across_two_buildings(build, first) -> None:
    snapshot, periods = _school({1: [(SHARED, 60)], 2: [(SHARED, 60)]}, None, weeks=5)
    if first == 2:
        # Without its 08:30 lesson class 2 is no longer the first of the day by itself.
        closed = tuple(
            Unavailability(UnavailableResource.CLASS, 2, row)
            for row in periods
            if row.building_id == 2 and (row.start_local.hour, row.start_local.minute) == (8, 30)
        )
        snapshot = replace(snapshot, unavailable=(*snapshot.unavailable, *closed))
    ruled = _with(snapshot, periods, _priority((first,)))

    candidate = build(ruled, periods)
    plain = build(snapshot, periods)

    def early(snap, built) -> int:
        return sum(week[first] for _key, week in sorted(_by_week(snap, built).items())[:2])

    assert early(ruled, candidate) > early(snapshot, plain)
    assert _placed(candidate) >= _placed(plain)


def _two_building_school(seed: int):
    random_ = random.Random(seed)
    weeks = 2
    classes = (1, 2, 3)[: random_.randint(2, 3)]
    hours = {
        class_id: [(SHARED, random_.randint(8, 16) * weeks)]
        + ([(OWN, random_.randint(4, 12) * weeks)] if random_.random() < 0.5 else [])
        for class_id in classes
    }
    snapshot, periods = _school(hours, None, weeks=weeks)
    if random_.random() < 0.5:
        closed = random_.choice(classes)
        snapshot = _only_on(snapshot, periods, closed, set(random_.sample(range(5), 3)))
    if random_.random() < 0.5:
        rule = _balance(classes, random_.choice((0, 60, 180)))
    else:
        rule = _priority((random_.choice(classes),))
    return snapshot, periods, rule


@ROUTES
@WEIGHTS
def test_random_two_building_schools_that_fit_never_lose_minutes(build, weights) -> None:
    lost = {}
    for seed in range(20):
        snapshot, periods, rule = _two_building_school(seed)
        ruled_snapshot = _with(snapshot, periods, rule)
        plain = _placed(build(snapshot, periods, weights))
        ruled = _placed(build(ruled_snapshot, periods, weights))
        if ruled < plain and not over_capacity(ruled_snapshot, periods):
            lost[seed] = (ruled, plain)

    assert not lost, lost


# Digests of the parent commit: a school without an order gets the same timetable.
NO_ORDER_DIGESTS = {
    "unweighted-constructive": ("0b7d3619d8a28291", "9b149e6327cbf069", "e182d4892c32e33b"),
    "unweighted-recovery": ("08072e948d497bac", "94b2be12bee1633a", "e182d4892c32e33b"),
    "weighted-constructive": ("045b27e6f051de02", "6a0a1e1cf96c972e", "795dff37eb593069"),
    "weighted-recovery": ("de2698d8bf2ad347", "c82d14b5b099d541", "b562eaea0e3a2a88"),
}


@ROUTES
@WEIGHTS
def test_without_an_order_the_timetable_is_the_same(build, weights, request) -> None:
    digests = tuple(
        candidate_digest(build(*_two_building_school(seed)[:2], weights))[:16] for seed in range(3)
    )

    assert digests == NO_ORDER_DIGESTS[request.node.callspec.id]


def _option_pass(build, snapshot, periods):
    """One strict unweighted pass, ready to list the options of a period."""
    arguments = dict(should_cancel=None, weights=None, strict=True, fill=False)
    if build is _constructive:
        pass_ = constructive._ConstructionPass(
            snapshot, periods, deadline=None, weekly_reference=None, **arguments
        )
        assert pass_.prepare_options()
        pass_.initialize_presence()
        pass_.walk_options = pass_.options_by_period
    else:
        pass_ = recovery_construction._RecoveryPass(
            snapshot, periods, deadline=monotonic() + 60, **arguments
        )
        assert pass_.prepare_eligible()
        pass_.initialize_options()
    return pass_


def _at(periods, building: int, hour: int, minute: int):
    return next(
        row
        for row in periods
        if row.school_date == MONDAY
        and row.building_id == building
        and (row.start_local.hour, row.start_local.minute) == (hour, minute)
    )


def _offered(pass_, period) -> set[int]:
    return {row.assignment_id for row, _rooms in pass_.period_options(period)[0]}


@ROUTES
def test_a_lesson_gives_way_to_a_better_class_that_starts_later(build) -> None:
    snapshot, periods = _school({1: [(SHARED, 20)], 2: [(SHARED, 20)]}, None, weeks=2)
    pass_ = _option_pass(build, _with(snapshot, periods, _priority((1,))), periods)

    # 08:30 in building 2 would cost the 09:00 lesson of the priority class.
    assert 200 + SHARED not in _offered(pass_, _at(periods, 2, 8, 30))
    assert 100 + SHARED in _offered(pass_, _at(periods, 1, 9, 0))


@ROUTES
def test_a_wanted_lesson_does_not_give_way(build) -> None:
    snapshot, periods = _school({1: [(SHARED, 20)], 2: [(SHARED, 20)]}, None, weeks=2)
    pass_ = _option_pass(build, _with(snapshot, periods, _priority((1,))), periods)
    pass_.wants = lambda assignment, _period: assignment.assignment_id == 200 + SHARED

    assert 200 + SHARED in _offered(pass_, _at(periods, 2, 8, 30))


def test_a_necessary_lesson_does_not_give_way() -> None:
    snapshot, periods = _school({1: [(SHARED, 4)], 2: [(SHARED, 4)]}, None, weeks=1)
    ruled = _with(snapshot, periods, _priority((1,)))
    first, second = ruled.assignments
    period, later = _at(periods, 2, 8, 30), _at(periods, 1, 9, 0)

    def offered(necessary: bool) -> list:
        return give_way_to_later_lessons(
            ruled,
            ClassTurns.of(ruled.school_rules),
            [(second, (302,))],
            period,
            scores={(second.assignment_id, 302): (necessary, 0, 0)},
            wants=lambda *_: False,
            day_periods=(period, later),
            eligible_at=lambda _period: (first,),
            rooms_at=lambda *_: (301,),
            left={first.assignment_id: 240},
            day_buildings={},
        )

    assert offered(False) == []
    assert offered(True) == [(second, (302,))]


@ROUTES
@pytest.mark.parametrize("why", ["class taken", "no room", "second gap"])
def test_a_better_class_that_cannot_be_taught_later_takes_nothing(build, why) -> None:
    snapshot, periods = _school({1: [(SHARED, 20), (OWN, 20)], 2: [(SHARED, 20)]}, None, weeks=2)
    pass_ = _option_pass(build, _with(snapshot, periods, _priority((1,))), periods)
    rows = pass_.assignments
    if why == "class taken":
        pass_.occupy(rows[100 + OWN], _at(periods, 1, 9, 0), 301, OWN)
    elif why == "no room":
        name = "open_rooms" if build is _constructive else "free_rooms"
        free = getattr(pass_, name)
        setattr(
            pass_,
            name,
            lambda row, *rest: () if row.assignment_id == 100 + SHARED else free(row, *rest),
        )
    else:
        pass_.admits_class_days = lambda row, *_: row.assignment_id != 100 + SHARED

    assert 200 + SHARED in _offered(pass_, _at(periods, 2, 8, 30))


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
    balance = ClassOrder(1, (3, 1), (THURSDAY, MONDAY), 60)
    again = replace(balance, class_ids=(1, 3, 3))
    priority = ClassOrder(1, (1, 3), (MONDAY,))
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
                - max(order.max_difference_minutes, minutes),
            )
            for class_id in class_ids
            if class_id in after
        )
    behind = int(day in priority.days and not set(priority.class_ids) & set(class_ids))

    assert turns.rank(1, class_ids, day, minutes) == (above, behind)


def _excess_of(snapshot, rules, distribution, *, weighted: bool = False) -> int:
    """The domain measure on a quota plan: one synthetic lesson per weekly quota.

    ``weighted`` counts an earlier week more, as the annual stage does.
    """
    turns = ClassTurns.of(rules)
    for lesson in snapshot.protected_lessons:
        row = snapshot.assignment_for(lesson.assignment_id)
        period = lesson.period
        turns.add(row.teacher_id, row.class_ids, period.school_date, period.duration_minutes)
    for (identity, week, duration), count in distribution.counts.items():
        row = snapshot.assignment_for(identity)
        day = MONDAY + timedelta(weeks=week)
        turns.add(row.teacher_id, row.class_ids, day, duration * count)
    if not weighted:
        return sum(turns.excess().values())
    weeks = max(week for _identity, week, _duration in distribution.counts) + 1
    return sum(
        (weeks - (iso[1] - iso_week_of(MONDAY)[1])) * minutes
        for (_rule, iso), minutes in turns.excess().items()
    )


def test_the_annual_plan_shares_the_weeks_without_a_later_end_or_more_waste() -> None:
    snapshot, periods = _school({1: [(SHARED, 60)], 3: [(SHARED, 30)]}, None, weeks=4)
    ruled = _with(snapshot, periods, _balance((1, 3), 60))

    plain = plan_annual_quotas(snapshot, periods, time_limit_seconds=30.0)
    plan = plan_annual_quotas(ruled, periods, time_limit_seconds=30.0)

    assert plan.latest_week <= plain.latest_week
    assert plan.waste_minutes <= plain.waste_minutes
    assert _excess_of(ruled, ruled.school_rules, plan.distribution) < _excess_of(
        ruled, ruled.school_rules, plain.distribution
    )


def test_the_annual_priority_does_not_push_its_class_out_of_the_rule_period() -> None:
    snapshot, periods = _school({1: [(SHARED, 40)], 3: [(SHARED, 40)]}, None, weeks=4)
    ruled = _with(snapshot, periods, _priority((3,), ends_on=MONDAY + timedelta(days=11)))

    def in_period(school) -> int:
        plan = plan_annual_quotas(school, periods, time_limit_seconds=30.0)
        return sum(
            count
            for (identity, week, _duration), count in plan.distribution.counts.items()
            if identity // 100 == 3 and week < 2
        )

    assert in_period(ruled) >= in_period(snapshot)


def test_the_annual_order_stage_has_a_deterministic_limit(monkeypatch) -> None:
    snapshot, periods = _school({1: [(SHARED, 20)], 3: [(SHARED, 10)]}, None, weeks=2)
    ruled = _with(snapshot, periods, _balance((1, 3), 60))
    limits = []
    solve = cp_model.CpSolver.Solve

    def recording(solver, *args, **kwargs):
        limits.append(solver.parameters.max_deterministic_time)
        return solve(solver, *args, **kwargs)

    monkeypatch.setattr(cp_model.CpSolver, "Solve", recording)
    plan_annual_quotas(ruled, periods, time_limit_seconds=30.0)

    assert limits[-1] == annual_model.ANNUAL_ORDER_DETERMINISTIC_TIME


def _order_model(snapshot, periods):
    model = cp_model.CpModel()
    demands = _quota_demands(snapshot, periods, monotonic() + 60, monotonic())
    variables = _add_quota_variables(model, demands, monotonic() + 60, monotonic(), snapshot)
    model.Minimize(sum(variables[-1]))
    return model, variables[0]


def _solved(model, quotas) -> tuple[float, SimpleNamespace]:
    solver = cp_model.CpSolver()
    assert solver.Solve(model) == cp_model.OPTIMAL
    counts = {key: solver.Value(variable) for key, variable in quotas.items()}
    return solver.ObjectiveValue(), SimpleNamespace(counts=counts)


@pytest.mark.parametrize("seed", range(12))
def test_the_annual_cost_is_the_domain_measure(seed) -> None:
    snapshot, periods, _rules = _random_school(seed)
    classes = tuple(sorted({row.class_ids[0] for row in snapshot.assignments}))
    ruled = _with(snapshot, periods, _balance(classes, 60))

    cost, distribution = _solved(*_order_model(ruled, periods))

    assert cost == _excess_of(ruled, ruled.school_rules, distribution, weighted=True)


def test_the_annual_cost_counts_the_protected_lessons() -> None:
    snapshot, periods = _school({1: [(SHARED, 20)], 3: [(SHARED, 20)]}, None, weeks=2)
    given = tuple(
        row
        for row in _constructive(snapshot, periods).lessons
        if row.assignment_id // 100 == 1 and row.period.school_date < THURSDAY
    )
    assert given
    ruled = _with(replace(snapshot, protected_lessons=given), periods, _balance((1, 3), 0))

    cost, distribution = _solved(*_order_model(ruled, periods))

    assert cost == _excess_of(ruled, ruled.school_rules, distribution, weighted=True)


# The teacher has 39 starts that week, 8 on Thursday: 31 lessons fit outside it.
@pytest.mark.parametrize(("hours", "forced_on_thursday"), [((31, 8), 0), ((38, 1), 6)])
def test_the_annual_cost_of_some_weekdays_counts_only_the_lessons_on_them(
    hours, forced_on_thursday
) -> None:
    snapshot, periods = _school({1: [(SHARED, hours[0])], 3: [(SHARED, hours[1])]}, None, weeks=1)
    ruled = _with(snapshot, periods, _balance((1, 3), 0, weekdays=(3,)))

    assert _solved(*_order_model(ruled, periods))[0] == forced_on_thursday * 60


def test_the_annual_priority_cost_rewards_the_early_lessons_of_the_rule() -> None:
    snapshot, periods = _school({1: [(SHARED, 20)], 3: [(SHARED, 20)]}, None, weeks=2)
    ruled = _with(snapshot, periods, _priority((3,)))
    model, quotas = _order_model(ruled, periods)
    for (identity, week, _duration), variable in quotas.items():
        if identity // 100 == 3:
            model.Add(variable == (12, 8)[week])

    # Two plan weeks: week 0 weighs 2 and week 1 weighs 1.
    assert _solved(model, quotas)[0] == -(2 * 12 * 60 + 1 * 8 * 60)


def test_a_period_order_tries_the_next_class_when_the_best_is_taken() -> None:
    snapshot, periods = _school(
        {1: [(SHARED, 20)], 3: [(SHARED, 20), (OWN, 20)], 4: [(SHARED, 20)]}, None, weeks=2
    )
    rows = {row.assignment_id: row for row in snapshot.assignments}
    options = [
        (rows[identity], (min(rows[identity].eligible_room_ids),))
        for identity in (100 + SHARED, 300 + SHARED, 300 + OWN, 400 + SHARED)
    ]
    turns = ClassTurns.of(
        SchoolRuleSet.of((), class_orders=(ClassOrder(SHARED, (1, 3, 4), (MONDAY,), 0),))
    )
    turns.add(SHARED, (1,), MONDAY, 120)
    turns.add(SHARED, (4,), MONDAY, 60)
    period = next(row for row in periods if row.school_date == MONDAY and row.building_id == 1)

    selected = constructive._select_period_in_order(
        options, period, turns, wants=lambda *_: False, deadline=None
    )

    assert sorted(row.assignment_id for row, _room in selected) == [300 + OWN, 400 + SHARED]


@ROUTES
def test_a_class_order_keeps_the_lesson_a_weekly_minimum_wants(build) -> None:
    snapshot, periods = _school({1: [(SHARED, 40)], 3: [(SHARED, 40)]}, None, weeks=4)
    minimum = SchoolRule(
        RuleKind.TEACHER_HOURS,
        (RuleTarget(TargetKind.TEACHER, SHARED), RuleTarget(TargetKind.CLASS, 1)),
        2,
        strength=RuleStrength.HARD,
        params={"min_minutes": 240},
        id=3,
    )
    ruled = _with(snapshot, periods, minimum, _priority((3,)))

    weeks = sorted(_by_week(ruled, build(ruled, periods)).items())

    assert weeks[0][1][1] >= 240


def test_hours_of_an_inactive_teacher_do_not_make_the_plan_incomplete() -> None:
    snapshot, periods = _school({1: [(SHARED, 4)], 3: [(OWN, 4)]}, None, weeks=2)
    snapshot = replace(snapshot, inactive_teacher_ids=frozenset({OWN}))
    ruled = _with(snapshot, periods, _priority((1,)))
    built = []

    def build(target, _book_ahead):
        built.append(target)
        return SimpleNamespace(unplaced=[SimpleNamespace(assignment_id=300 + OWN, minutes=240)])

    keep_every_hour(ruled, periods, build, lambda: False)

    assert len(built) == 1


def test_a_rule_orders_only_the_classes_its_teacher_teaches() -> None:
    snapshot, periods = _school(
        {1: [(SHARED, 4)], 3: [(SHARED, 4), (OWN, 4)], 4: [(OWN, 4)]}, None, weeks=2
    )
    both = (SHARED, OWN)

    def orders(*rules):
        return [
            (row.teacher_id, row.class_ids)
            for row in (
                _with(snapshot, periods, *rules).school_rules or SchoolRuleSet(())
            ).class_orders
        ]

    assert orders(_balance((1, 3, 4))) == [(SHARED, (1, 3))]
    assert orders(_balance((1, 4))) == []
    assert orders(_priority((1,), teachers=both)) == [(SHARED, (1,))]


def test_a_joint_lesson_of_the_teacher_counts_each_of_its_classes() -> None:
    snapshot, periods = _school({1: [(SHARED, 4)]}, None, weeks=2)
    joint = replace(snapshot.assignments[0], class_ids=(1, 4))
    snapshot = replace(snapshot, assignments=(joint,))

    ruled = _with(snapshot, periods, _balance((1, 4, 5)))

    assert [row.class_ids for row in ruled.school_rules.class_orders] == [(1, 4)]


def _first_week(snapshot, candidate) -> dict[int, int]:
    return dict(min(_by_week(snapshot, candidate).items())[1])


@ROUTES
def test_a_difference_below_one_lesson_does_not_put_its_classes_last(build) -> None:
    hours = {class_id: [(SHARED, 20)] for class_id in (1, 3, 4)}
    snapshot, periods = _school(hours, None, weeks=3)
    ruled = _with(snapshot, periods, _balance((3, 4), 0))

    candidate = build(ruled, periods)

    assert _first_week(ruled, candidate) == _first_week(snapshot, build(snapshot, periods))


def test_a_class_without_hours_left_does_not_hold_the_others_back() -> None:
    snapshot, periods = _school({1: [(SHARED, 4)], 3: [(SHARED, 4)]}, None, weeks=2)
    joint = replace(snapshot.assignments[1], class_ids=(3, 4))
    rows = (snapshot.assignments[0], joint)
    remaining = {100 + SHARED: 240, 300 + SHARED: 240}
    order = ClassOrder(SHARED, (1, 3), (MONDAY,), 60)
    turns = ClassTurns.of(SchoolRuleSet.of((), class_orders=(order,)), rows, remaining)
    turns.add(SHARED, (1,), MONDAY, 120)

    assert turns.rank(SHARED, (1,), MONDAY, 60) == (120, 0)
    remaining[300 + SHARED] = 0
    assert turns.rank(SHARED, (1,), MONDAY, 60) == (0, 0)
    # An update can take a lesson back, and then the class counts again.
    remaining[300 + SHARED] = 60
    assert turns.rank(SHARED, (1,), MONDAY, 60) == (120, 0)


@ROUTES
def test_the_classes_left_are_not_held_back_after_one_ends(build) -> None:
    hours = {1: [(SHARED, 60)], 3: [(SHARED, 8)], 4: [(SHARED, 60)]}
    snapshot, periods = _school(hours, None, weeks=5)
    ruled = _with(snapshot, periods, _balance((1, 3)))

    weeks = sorted(_by_week(ruled, build(ruled, periods)).items())

    # Class 3 ends in week 2; class 1 then grows past it instead of waiting for class 4.
    second = weeks[1][1]
    assert weeks[0][1][3] + second[3] == 8 * 60
    assert second[1] >= 10 * 60


@ROUTES
@pytest.mark.parametrize("kind", ["priority", "balance"])
def test_buildings_with_the_same_hours_and_no_travel(build, kind, monkeypatch) -> None:
    monkeypatch.setitem(STARTS, 2, STARTS[1])
    snapshot, periods = _school({1: [(SHARED, 60)], 2: [(SHARED, 60)]}, None, weeks=5)
    snapshot = replace(snapshot, travel_minutes=0)
    rule = _priority((2,)) if kind == "priority" else _balance((1, 2), 120)
    ruled = _with(snapshot, periods, rule)

    candidate = build(ruled, periods)
    plain = build(snapshot, periods)

    if kind == "priority":

        def early(snap, built) -> int:
            return sum(week[2] for _key, week in sorted(_by_week(snap, built).items())[:2])

        assert early(ruled, candidate) > early(snapshot, plain)
    else:
        spreads = _spread_while_both_have_hours(ruled, candidate, (1, 2))
        assert spreads and max(spreads) <= 120
    assert _placed(candidate) >= _placed(plain)


@pytest.mark.parametrize("priority", [False, True], ids=["balance", "balance-and-priority"])
def test_the_annual_plan_shares_the_first_weeks_of_unequal_totals(priority) -> None:
    snapshot, periods = _school({1: [(SHARED, 60)], 3: [(SHARED, 30)]}, None, weeks=4)
    rules = [_balance((1, 3), 60)] + ([_priority((1,), identity=2)] if priority else [])
    plan = plan_annual_quotas(_with(snapshot, periods, *rules), periods, time_limit_seconds=30.0)

    weeks: dict = defaultdict(lambda: defaultdict(int))
    for (identity, week, duration), count in plan.distribution.counts.items():
        weeks[week][identity // 100] += duration * count
    given = 0
    spreads = []
    for _week, minutes in sorted(weeks.items()):
        given += minutes[3]
        if given >= 30 * 60:
            break
        spreads.append(abs(minutes[1] - minutes[3]))

    assert spreads and max(spreads) <= 60


@ROUTES
@pytest.mark.parametrize("seed", [41, 70, 100])
def test_an_overload_elsewhere_keeps_the_hours_of_the_ordered_teacher(build, seed) -> None:
    snapshot, periods, rules = _random_school(seed)
    other = Assignment(577, (5,), 77, 77, frozenset({305}), (ModuleRequirement(577, 1, 60000),))
    snapshot = replace(
        snapshot,
        assignments=(*snapshot.assignments, other),
        class_building_ids={**snapshot.class_building_ids, 5: 1},
        room_building={**snapshot.room_building, 305: 1},
    )

    def mine(school) -> int:
        lessons = build(school, periods).lessons
        return sum(row.credit_minutes for row in lessons if row.assignment_id != 577)

    assert mine(_with(snapshot, periods, *rules)) >= mine(snapshot)


def _school_of_other_teachers(seed: int):
    """Classes that share the ordered teacher and have lessons of three others."""
    rng = random.Random(seed)
    classes = (1, 2, 3)[: rng.randint(2, 3)]
    hours = {row: [(SHARED, rng.randint(4, 16) * 2)] for row in classes}
    for row in classes:
        for teacher in (10, 11, 12):
            if rng.random() < 0.5:
                hours[row].append((teacher, rng.randint(6, 16) * 2))
    snapshot, periods = _school(hours, None, weeks=2)
    for row in classes:
        if rng.random() < 0.4:
            open_days = set(rng.sample(range(5), rng.randint(2, 4)))
            snapshot = _only_on(snapshot, periods, row, open_days)
    closed = []
    for teacher in (10, 11, 12):
        if rng.random() < 0.5:
            open_days = set(rng.sample(range(5), rng.randint(2, 3)))
            closed += [
                Unavailability(UnavailableResource.TEACHER, teacher, row)
                for row in periods
                if row.school_date.weekday() not in open_days
            ]
    rules = []
    if rng.random() < 0.6:
        rules.append(_balance(classes, rng.choice((0, 60, 180))))
    if not rules or rng.random() < 0.4:
        rules.append(_priority((rng.choice(classes),), identity=2))
    return replace(snapshot, unavailable=(*snapshot.unavailable, *closed)), periods, rules


@pytest.mark.parametrize(
    ("unplaced", "plans"),
    [(None, 1), (110, 1), (312, 1), (211, 2)],
    ids=["complete", "the-overload", "linked-to-the-overload", "apart-from-it"],
)
def test_the_second_plan_is_only_built_where_every_hour_fits(unplaced, plans) -> None:
    """Teacher 9 links class 3 to class 1, which has more hours than places."""
    snapshot, periods = _school(
        {1: [(SHARED, 8), (OWN, 200)], 2: [(11, 20)], 3: [(SHARED, 8), (12, 8)]}, None, weeks=1
    )
    left = () if unplaced is None else (SimpleNamespace(assignment_id=unplaced, minutes=60),)
    built = []

    def build(_school, _book_ahead) -> SimpleNamespace:
        built.append(1)
        return SimpleNamespace(unplaced=left)

    ruled = _with(snapshot, periods, _balance((1, 3)))
    keep_every_hour(ruled, periods, build, lambda: False)

    assert len(built) == plans


@pytest.mark.parametrize("link", ["finished", "inactive"])
def test_lessons_that_nobody_places_do_not_carry_an_overload(link) -> None:
    """Teacher 9 would link class 3 to class 1, but has no hour to give there."""
    snapshot, periods = _school(
        {1: [(SHARED, 8), (OWN, 200)], 3: [(SHARED, 8), (12, 8)]}, None, weeks=1
    )
    if link == "finished":
        snapshot = replace(snapshot, executed_minutes={309: {309: 480}})
    else:
        snapshot = replace(snapshot, inactive_teacher_ids=frozenset({SHARED}))

    reached = _reached_by_an_overload(snapshot, periods)

    assert ("class", 1) in reached
    assert ("teacher", 12) not in reached


@ROUTES
@pytest.mark.parametrize("seed", [0, 58, 91, 114, 182])
def test_an_order_costs_no_hour_of_another_teacher_of_the_class(build, seed) -> None:
    snapshot, periods, rules = _school_of_other_teachers(seed)

    ruled = build(_with(snapshot, periods, *rules), periods)

    assert _placed(ruled) >= _placed(build(snapshot, periods))


@ROUTES
def test_asking_about_a_later_lesson_leaves_the_block_wait_as_it_was(build) -> None:
    snapshot, periods = _school({1: [(SHARED, 20)], 3: [(SHARED, 20)]}, None, weeks=2)
    ruled = _with(snapshot, periods, _priority((1,)))
    shapes = tuple(AssignmentShape(row, concentrated=True) for row in (109, 309))
    blocks = BlockRules(shapes)
    ruled = replace(ruled, school_rules=replace(ruled.school_rules, block_rules=blocks))
    pass_ = _option_pass(build, ruled, periods)
    pass_.hold_order = True
    pass_.last_eligible = {row: periods[-1].start_utc for row in (109, 309)}
    later = max(pass_.block_gate.earlier, key=lambda row: len(pass_.block_gate.earlier[row]))

    rooms = pass_.later_rooms(pass_.assignments[later], _at(periods, 1, 9, 0))

    assert rooms == ()
    assert pass_.block_gate.waited == set()


def test_an_update_refuses_a_later_lesson_that_breaks_the_presence_minimum() -> None:
    snapshot, periods = _school({1: [(SHARED, 20)]}, None, weeks=1)
    snapshot = replace(snapshot, teacher_presence=(TeacherPresenceRule(SHARED, True, 120, 60),))
    pass_ = _option_pass(_recovery, _with(snapshot, periods, _priority((1,))), periods)
    row = pass_.assignments[100 + SHARED]

    # The last lesson of the day cannot reach two hours of presence.
    assert pass_.later_rooms(row, _at(periods, 1, 17, 10)) == ()
    assert pass_.later_rooms(row, _at(periods, 1, 9, 0))
    assert pass_.remaining[row.assignment_id] == 20 * 60
    assert not any(pass_.selections.values())
    assert not any(pass_.teacher_day_buildings.values())
