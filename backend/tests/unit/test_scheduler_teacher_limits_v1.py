"""Teacher hours, teacher days and role margins in the engine (Phase 4 S9)."""

from __future__ import annotations

import random
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from time import monotonic

import pytest

from app.scheduler.application import publishing
from app.scheduler.domain import diagnostics
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    PlanningSnapshot,
    SchedulingStrategy,
)
from app.scheduler.domain.candidate_validation import (
    ValidationViolationCode,
    validate_candidate,
    week_violations,
)
from app.scheduler.domain.diagnostics import DiagnosisCode, unplaced_cause_map
from app.scheduler.domain.projection import ModuleRequirement
from app.scheduler.domain.role_capacity import TeacherRole, iso_week_of
from app.scheduler.domain.rule_primitives import ClassHourRules, SchoolRuleSet, TeacherWeekLimit
from app.scheduler.domain.rule_shortfalls import rule_shortfalls
from app.scheduler.domain.school_rules import (
    RuleKind,
    RuleStatus,
    RuleStrength,
    RuleTarget,
    SchoolRule,
    TargetKind,
    TargetRole,
    TeachingDay,
    proportional_minutes,
    rule_conflicts,
    rule_sentence,
)
from app.scheduler.domain.substitution import (
    LessonFact,
    SubstituteWeekFacts,
    TeacherFact,
    WeekGridBlock,
    common_lesson_minutes,
    school_days,
    teacher_limit_exclusions,
)
from app.scheduler.domain.teacher_limits import remaining_limits
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.recovery_construction import construct_recovery
from app.scheduler.infrastructure.rule_translation import RuleScope, translate_rules
from tests.unit.test_scheduler_class_hours_construction_v1 import (
    MONDAY,
    OWN,
    SHARED,
    SHORT,
    TZ,
    WEDNESDAY,
    _school,
    _solve,
)

WEEK = tuple(MONDAY + timedelta(days=offset) for offset in range(5))
NAMES = {(TargetKind.TEACHER, SHARED): "Ana Exemplo", (TargetKind.CLASS, 1): "10A"}


def _rule(kind, params, *, classes=(), identity=7, **when) -> SchoolRule:
    targets = [RuleTarget(TargetKind.TEACHER, SHARED, TargetRole.INCLUDE)]
    targets += [RuleTarget(TargetKind.CLASS, row, TargetRole.INCLUDE) for row in classes]
    return SchoolRule(
        kind=kind,
        targets=tuple(targets),
        target_count=len(targets),
        strength=RuleStrength.HARD,
        status=RuleStatus.ACTIVE,
        params=params,
        id=identity,
        **when,
    )


def _translate(rules, dates=WEEK, hours: ClassHourRules | None = None) -> SchoolRuleSet | None:
    scope = RuleScope(
        timezone_name=TZ,
        dates=tuple(dates),
        assignments=(),
        building_on=lambda class_id, day: None,
        has_buildings=False,
        class_hours=hours,
        names=NAMES,
    )
    return translate_rules(rules, scope).school_rules


def _with(snapshot: PlanningSnapshot, periods, *rules, hours=None) -> PlanningSnapshot:
    days = sorted({period.school_date for period in periods})
    return replace(snapshot, school_rules=_translate(rules, days, hours))


def _taught(snapshot, candidate, teacher=SHARED, classes=()):
    """``{iso week: (minutes, distinct days)}`` of one teacher; a joint lesson counts once."""
    weeks: dict[int, list] = defaultdict(list)
    for lesson in candidate.lessons:
        assignment = snapshot.assignment_for(lesson.assignment_id)
        if assignment.teacher_id != teacher:
            continue
        if classes and not set(classes) & set(assignment.class_ids):
            continue
        weeks[lesson.period.school_date.isocalendar().week].append(lesson.period)
    return {
        week: (sum(row.duration_minutes for row in rows), len({row.school_date for row in rows}))
        for week, rows in weeks.items()
    }


def _partial(snapshot, periods) -> CandidateSchedule:
    candidate = construct_schedule(
        snapshot, periods, allow_partial=True, deadline=monotonic() + 120
    )
    assert candidate is not None
    return _valid(snapshot, candidate)


def _valid(snapshot, candidate) -> CandidateSchedule:
    report = validate_candidate(snapshot, candidate)
    assert report.valid, [row.message for row in report.violations[:5]]
    return candidate


def _recover(snapshot, periods) -> CandidateSchedule:
    updated = replace(snapshot, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY)
    candidate = construct_recovery(updated, periods, allow_partial=True, deadline=monotonic() + 120)
    assert candidate is not None
    return _valid(updated, candidate)


ROUTES = pytest.mark.parametrize(
    "build", [_partial, _solve, _recover], ids=["constructive", "cp", "recovery"]
)


@pytest.mark.parametrize(
    ("school_days", "week_days", "expected"),
    [(5, 5, 720), (4, 5, 600), (1, 1, 720), (0, 1, 0), (1, 5, 120)],
)
def test_proportional_value_of_a_short_week(school_days, week_days, expected) -> None:
    assert (
        proportional_minutes(720, school_days=school_days, week_days=week_days, lesson_minutes=60)
        == expected
    )


def test_r13_exactly_12_hours_in_a_week_of_4_school_days() -> None:
    snapshot, periods = _school({1: [(SHARED, 20)]}, None, weeks=1)
    periods = tuple(row for row in periods if row.school_date != WEDNESDAY)
    snapshot = replace(snapshot, blocked_dates=frozenset({WEDNESDAY}))
    rule = _rule(
        RuleKind.TEACHER_HOURS,
        {"min_minutes": 720, "max_minutes": 720, "proportional": True},
    )

    candidate = _partial(_with(snapshot, periods, rule), periods)

    assert sum(row.period.duration_minutes for row in candidate.lessons) == 600


@pytest.mark.parametrize(("weekdays", "reserved"), [((0, 1, 2, 3, 4), 0), ((0, 1), 36), (None, 60)])
def test_r34_role_margin_of_the_week(weekdays, reserved) -> None:
    snapshot, _ = _school({1: [(SHARED, 10)]}, None, weeks=1)
    snapshot = replace(
        snapshot,
        teacher_roles=(TeacherRole(SHARED, 1, 80 * 60),),
        role_weeks_per_year=40,
        role_margin_percent=50,
    )
    if weekdays is not None:
        rule = _rule(RuleKind.ROLE_MARGIN, {"margin_percent": 100}, weekdays=weekdays)
        snapshot = replace(snapshot, school_rules=_translate([rule]))
    week = MONDAY.isocalendar()[:2]

    cap = snapshot.weekly_teaching_cap(SHARED, *week)

    assert snapshot.teacher_available_minutes(SHARED, *week) - cap == reserved


def test_r35_a_minimum_that_cannot_be_met_is_a_shortfall_of_the_rule() -> None:
    snapshot, periods = _school({1: [(SHARED, 10)]}, None, weeks=1)
    rule = _rule(RuleKind.TEACHER_HOURS, {"min_minutes": 720, "max_minutes": 720})
    snapshot = _with(snapshot, periods, rule)

    candidate = _partial(snapshot, periods)

    assert [
        (row.rule_id, row.sentence, row.missing_minutes)
        for row in rule_shortfalls(snapshot, candidate)
    ] == [(7, rule_sentence(rule, NAMES), 120)]
    assert sum(row.period.duration_minutes for row in candidate.lessons) == 600


def test_single_weekday_minimum_with_a_class() -> None:
    rule = _rule(
        RuleKind.TEACHER_HOURS,
        {"min_minutes": 60, "proportional": True},
        classes=(1,),
        weekdays=(3,),
    )
    thursday = MONDAY + timedelta(days=3)

    full = _translate([rule]).teacher_limits
    without = _translate([rule], [day for day in WEEK if day != thursday])

    assert [(row.days, row.class_ids, row.min_minutes) for row in full] == [((thursday,), (1,), 60)]
    assert without is None


def test_r42_without_these_rules_the_snapshot_keeps_the_same_form() -> None:
    assert _translate([]) is None
    assert set(_translate([], hours=ClassHourRules(max_day_minutes=420)).to_dict()) == {
        "assignment_blocks",
        "class_hours",
    }


def test_limits_and_margins_round_trip_and_change_the_digest() -> None:
    rules = _translate(
        [
            _rule(RuleKind.TEACHER_DAYS, {"max_days": 2}, classes=(1,)),
            _rule(RuleKind.ROLE_MARGIN, {"margin_percent": 100}),
        ]
    )

    again = SchoolRuleSet.from_dict(rules.to_dict())

    assert again == rules
    assert again.cache_text() == rules.cache_text()
    assert rules.cache_text() != SchoolRuleSet.of(()) and len(rules.cache_text()) == 64


@ROUTES
def test_no_more_than_two_days_a_week(build) -> None:
    snapshot, periods = _school({1: [(SHARED, 16), (OWN, 20)], 2: [(SHARED, 8)]}, None, weeks=3)
    snapshot = _with(snapshot, periods, _rule(RuleKind.TEACHER_DAYS, {"max_days": 2}))

    candidate = build(snapshot, periods)

    taught = _taught(snapshot, candidate)
    assert max(days for _, days in taught.values()) == 2
    assert sum(minutes for minutes, _ in taught.values()) == 24 * 60


@ROUTES
def test_both_maxima_across_two_buildings(build) -> None:
    snapshot, periods = _school({1: [(SHARED, 15), (OWN, 20)], 2: [(SHARED, 9)]}, None, weeks=3)
    snapshot = _with(
        snapshot,
        periods,
        _rule(RuleKind.TEACHER_HOURS, {"max_minutes": 480}),
        _rule(RuleKind.TEACHER_DAYS, {"max_days": 2}, identity=8),
    )

    candidate = build(snapshot, periods)

    taught = _taught(snapshot, candidate)
    assert max(minutes for minutes, _ in taught.values()) == 480
    assert max(days for _, days in taught.values()) <= 2
    assert sum(minutes for minutes, _ in taught.values()) == 24 * 60


@ROUTES
def test_a_class_scope_leaves_the_other_lessons_free(build) -> None:
    snapshot, periods = _school({1: [(OWN, 6)], 2: [(SHARED, 8)], 3: [(OWN, 6)]}, None, weeks=2)
    joint = Assignment(
        assignment_id=190,
        class_ids=(1, 3),
        subject_id=50,
        teacher_id=SHARED,
        eligible_room_ids=frozenset({301}),
        modules=(ModuleRequirement(190, 1, 8 * 60),),
    )
    snapshot = replace(snapshot, assignments=(*snapshot.assignments, joint))
    rule = _rule(RuleKind.TEACHER_DAYS, {"max_days": 1}, classes=(1,))
    snapshot = _with(snapshot, periods, rule)

    candidate = build(snapshot, periods)

    assert {days for _, days in _taught(snapshot, candidate, classes=(1,)).values()} == {1}
    assert sum(minutes for minutes, _ in _taught(snapshot, candidate).values()) == 16 * 60


@pytest.mark.parametrize(
    ("joint_hours", "rule"),
    [
        (8, _rule(RuleKind.TEACHER_DAYS, {"max_days": 1})),
        (4, _rule(RuleKind.TEACHER_HOURS, {"max_minutes": 120})),
    ],
    ids=["days", "hours"],
)
def test_the_day_repair_keeps_the_maxima_of_a_joint_lesson(joint_hours, rule) -> None:
    """Short days make the repair borrow lessons; a full teacher week must stay as it is.

    Both cases give an invalid timetable when the repair ignores the maximum.
    """
    snapshot, periods = _school({1: [(OWN, 8)], 2: [(SHARED, 2)], 3: [(OWN + 1, 8)]}, None, weeks=2)
    joint = Assignment(
        assignment_id=190,
        class_ids=(1, 3),
        subject_id=50,
        teacher_id=SHARED,
        eligible_room_ids=frozenset({301}),
        modules=(ModuleRequirement(190, 1, joint_hours * 60),),
    )
    snapshot = replace(snapshot, assignments=(*snapshot.assignments, joint))
    hours = ClassHourRules(max_day_minutes=420, max_week_minutes=2100, short_day=SHORT)
    snapshot = _with(snapshot, periods, rule, hours=hours)

    candidate = _partial(snapshot, periods)

    taught = _taught(snapshot, candidate)
    assert max(days for _, days in taught.values()) <= rule.params.get("max_days", 5)
    assert max(minutes for minutes, _ in taught.values()) <= rule.params.get("max_minutes", 9999)
    assert any(lesson.assignment_id == 190 for lesson in candidate.lessons)


@pytest.mark.parametrize("build", [_partial, _solve], ids=["constructive", "cp"])
def test_a_week_split_between_two_windows_keeps_one_maximum(build) -> None:
    snapshot, periods = _school(
        {1: [(SHARED, 12), (OWN, 30)], 2: [(SHARED, 6)]}, None, origin=WEDNESDAY, weeks=4
    )
    snapshot = _with(snapshot, periods, _rule(RuleKind.TEACHER_HOURS, {"max_minutes": 360}))

    candidate = build(snapshot, periods)

    taught = _taught(snapshot, candidate)
    assert max(minutes for minutes, _ in taught.values()) <= 360
    assert sum(minutes for minutes, _ in taught.values()) == 18 * 60


def test_an_update_keeps_protected_lessons_above_the_maximum_and_adds_nothing() -> None:
    snapshot, periods = _school({1: [(SHARED, 12), (OWN, 20)]}, None, weeks=2)
    published = _partial(snapshot, periods)
    protected = tuple(
        row
        for row in published.lessons
        if row.assignment_id == 100 + SHARED and row.period.school_date <= WEDNESDAY
    )
    assert sum(row.period.duration_minutes for row in protected) > 120
    updated = replace(
        _with(snapshot, periods, _rule(RuleKind.TEACHER_HOURS, {"max_minutes": 120})),
        protected_lessons=protected,
        baseline_lessons=published.lessons,
    )

    candidate = _recover(updated, periods)

    first = MONDAY.isocalendar().week
    assert _taught(updated, candidate)[first][0] == sum(
        row.period.duration_minutes for row in protected
    )
    assert _taught(updated, candidate)[first + 1][0] <= 120


def test_the_validator_refuses_a_week_above_each_maximum() -> None:
    snapshot, periods = _school({1: [(SHARED, 12)]}, None, weeks=1)
    candidate = _partial(snapshot, periods)
    limited = _with(
        snapshot,
        periods,
        _rule(RuleKind.TEACHER_HOURS, {"max_minutes": 60}),
        _rule(RuleKind.TEACHER_DAYS, {"max_days": 1}, identity=8),
    )

    codes = {row.code for row in validate_candidate(limited, candidate).violations}

    assert codes == {
        ValidationViolationCode.TEACHER_HOUR_LIMIT,
        ValidationViolationCode.TEACHER_DAY_LIMIT,
    }


def test_hours_left_out_by_a_maximum_name_the_rule() -> None:
    snapshot, periods = _school({1: [(SHARED, 12)]}, None, weeks=1)
    rule = _rule(RuleKind.TEACHER_HOURS, {"max_minutes": 600})
    snapshot = _with(snapshot, periods, rule)

    candidate = _partial(snapshot, periods)

    key = (100 + SHARED, 100 + SHARED)
    assert unplaced_cause_map(snapshot, candidate, periods) == {key: DiagnosisCode.SCHOOL_RULE}


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5, 6])
def test_random_small_schools(seed) -> None:
    """Every route gives a valid timetable and accounts for every minute."""
    draw = random.Random(seed)
    hours = {
        1: [(SHARED, draw.randint(4, 14)), (OWN, draw.randint(4, 20))],
        2: [(SHARED, draw.randint(2, 8))],
    }
    snapshot, periods = _school(hours, None, weeks=2, origin=draw.choice((MONDAY, WEDNESDAY)))
    rules = [
        _rule(
            RuleKind.TEACHER_HOURS,
            {
                "max_minutes": draw.randrange(240, 900, 60),
                "proportional": draw.random() < 0.5,
            },
            classes=draw.choice(((), (1,))),
        ),
        _rule(RuleKind.TEACHER_DAYS, {"max_days": draw.randint(1, 4)}, identity=8),
    ]
    snapshot = _with(snapshot, periods, *rules)
    total = sum(value for rows in hours.values() for _, value in rows) * 60

    for build in (_partial, _recover):
        candidate = build(snapshot, periods)
        placed = sum(row.period.duration_minutes for row in candidate.lessons)
        assert placed + sum(row.minutes for row in candidate.unplaced) == total, seed


def test_limit_refuses_only_the_lessons_it_counts() -> None:
    limit = TeacherWeekLimit(SHARED, WEEK, (1,), max_days=1)

    assert limit.counts((1, 3))
    assert not limit.counts((2,))


def test_lessons_already_given_leave_only_what_is_left_of_the_week() -> None:
    week = tuple(MONDAY + timedelta(days=offset) for offset in range(5))
    hours = TeacherWeekLimit(SHARED, week, min_minutes=120, max_minutes=600)
    days = TeacherWeekLimit(SHARED, week, max_days=2)
    classes = TeacherWeekLimit(SHARED, week, class_ids=(9,), max_minutes=600)
    given = [(SHARED, (1, 2), MONDAY, 60), (SHARED, (1,), MONDAY, 120), (OWN, (1,), MONDAY, 60)]

    left = remaining_limits((hours, days, classes), given)

    assert left == (
        TeacherWeekLimit(SHARED, week, max_minutes=420),
        TeacherWeekLimit(SHARED, week[1:], max_days=1),
        classes,
    )
    assert remaining_limits((hours, days), []) == (hours, days)


def test_an_update_reports_no_week_that_is_already_over() -> None:
    snapshot, periods = _school({1: [(SHARED, 10)]}, None, weeks=3)
    rule = _rule(RuleKind.TEACHER_HOURS, {"min_minutes": 720, "max_minutes": 720})
    third_week = datetime.combine(MONDAY + timedelta(weeks=2), time(0), tzinfo=UTC)
    snapshot = replace(_with(snapshot, periods, rule), now_utc=third_week)

    candidate = _recover(snapshot, periods)

    assert [row.missing_minutes for row in rule_shortfalls(snapshot, candidate)] == [120]


@ROUTES
def test_hours_a_class_already_had_count_for_its_week_limit(build) -> None:
    """8 of the 10 hours given by Wednesday leave 2 in this week and 10 in the next."""
    snapshot, periods = _school({1: [(SHARED, 12)]}, None, weeks=2)
    hours = ClassHourRules(max_week_minutes=600, given=((1, *iso_week_of(MONDAY), 480),))
    wednesday = datetime.combine(WEDNESDAY, time(0), tzinfo=UTC)
    snapshot = replace(_with(snapshot, periods, hours=hours), now_utc=wednesday)

    candidate = build(snapshot, periods)

    weeks = Counter()
    for lesson in candidate.lessons:
        weeks[iso_week_of(lesson.period.school_date)] += lesson.period.duration_minutes
    assert sorted(weeks.values()) == [120, 600]


def test_the_hours_already_had_break_the_week_limit_and_survive_serialization() -> None:
    hours = ClassHourRules(max_week_minutes=600, given=((1, *iso_week_of(MONDAY), 480),))
    snapshot, periods = _school({1: [(SHARED, 3)]}, None, weeks=1)
    snapshot = _with(snapshot, periods, hours=hours)
    lessons = _partial(
        replace(snapshot, school_rules=_translate([], hours=ClassHourRules())), periods
    ).lessons

    assert [row.code.value for row in week_violations(snapshot, 1, lessons)] == ["CLASS_HOUR_LIMIT"]
    assert ClassHourRules.from_dict(hours.to_dict()) == hours
    assert "given" not in ClassHourRules(max_week_minutes=600).to_dict()


def test_the_substitute_rounds_with_the_common_lesson_length_of_the_school() -> None:
    """250 minutes over 4 of 5 days is 200: 180 in 60-minute lessons, 240 in 120-minute ones."""
    days = [MONDAY + timedelta(days=offset) for offset in range(4)]
    rule = _rule(RuleKind.TEACHER_HOURS, {"max_minutes": 250, "proportional": True})
    context = SubstituteWeekFacts(
        monday=MONDAY,
        sunday=MONDAY + timedelta(days=6),
        iso_year=MONDAY.isocalendar().year,
        iso_week=MONDAY.isocalendar().week,
        timezone_name="Europe/Lisbon",
        week_start=MONDAY,
        week_end=MONDAY + timedelta(days=6),
        weeks_per_year=1,
        margin_percent=0,
        lunch_minimum=None,
        grid_by_day={
            day: (WeekGridBlock(day.weekday() + 1, None, day.weekday(), 540, 600),) for day in days
        },
        blocked_dates=frozenset(),
        meetings=(),
        role_rows_by_teacher={},
        slot_templates_by_teacher={},
        availability_by_teacher={},
        lunch_preferences_by_teacher={},
        published_intervals_by_teacher={},
        block_intervals_by_teacher={},
        school_rules=(rule,),
        has_buildings=False,
        class_building_ids={},
        class_building_days=(),
        timeslot_keys={},
        timeslot_by_key={},
        teaching_by_teacher={SHARED: (((1,), MONDAY, 120, time(9)),)},
    )
    starts = datetime.combine(days[1], time(9), tzinfo=UTC)
    lesson = LessonFact(days[1], starts, starts + timedelta(minutes=120), time(10), time(12), 301)
    effects = translate_rules(
        context.school_rules,
        RuleScope(
            timezone_name=context.timezone_name,
            dates=school_days(context),
            assignments=(),
            building_on=lambda class_id, day: None,
            has_buildings=False,
            lesson_minutes=common_lesson_minutes(context, lesson),
        ),
    )

    exclusions = teacher_limit_exclusions(
        context,
        TeacherFact(SHARED, False, None),
        lesson,
        [1],
        school_rules=effects.school_rules,
    )

    assert [row["code"] for row in exclusions] == ["school_rule"]


@pytest.mark.parametrize(
    ("minimum_classes", "maximum_classes", "maximum", "expected"),
    [
        ((), (), 360, 1),
        ((1,), (), 360, 1),
        ((), (1,), 360, 0),
        ((1,), (2,), 360, 0),
        ((), (), 720, 0),
    ],
)
def test_a_minimum_above_another_rules_maximum_is_a_contradiction(
    minimum_classes, maximum_classes, maximum, expected
) -> None:
    at_least = _rule(RuleKind.TEACHER_HOURS, {"min_minutes": 720}, classes=minimum_classes)
    at_most = _rule(
        RuleKind.TEACHER_HOURS, {"max_minutes": maximum}, classes=maximum_classes, identity=8
    )
    days = [TeachingDay(day, {None: ((time(9), time(17)),)}) for day in WEEK]

    assert len(rule_conflicts([at_least, at_most], days)) == expected


def test_the_refusing_rules_are_looked_up_once_per_proposal(monkeypatch) -> None:
    snapshot, periods = _school({1: [(SHARED, 10)]}, None, weeks=1)
    snapshot = _with(snapshot, periods, _rule(RuleKind.TEACHER_HOURS, {"max_minutes": 120}))
    candidate = _partial(snapshot, periods)
    calls = []
    real = diagnostics.unplaced_rule_sentences

    def counted(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(diagnostics, "unplaced_rule_sentences", counted)

    rows = publishing._partial_metrics(snapshot, candidate, periods, None)["unplaced"]

    assert [row["cause_code"] for row in rows] == ["SCHOOL_RULE"]
    assert len(calls) == 1


@pytest.mark.parametrize("build", [_partial, _solve], ids=["constructive", "cp"])
def test_exactly_six_hours_are_placed_in_every_week(build) -> None:
    snapshot, periods = _school({1: [(SHARED, 24), (OWN, 20)]}, None, weeks=4)
    exactly = _rule(RuleKind.TEACHER_HOURS, {"min_minutes": 360, "max_minutes": 360})
    snapshot = _with(snapshot, periods, exactly)

    candidate = build(snapshot, periods)

    assert rule_shortfalls(snapshot, candidate) == ()
    assert [minutes for minutes, _ in _taught(snapshot, candidate).values()] == [360] * 4
    assert sum(lesson.period.duration_minutes for lesson in candidate.lessons) == 44 * 60


def test_a_minimum_the_distribution_cannot_reach_is_reported_and_keeps_every_hour() -> None:
    snapshot, periods = _school({1: [(SHARED, 24), (OWN, 20)]}, None, weeks=4)
    snapshot = _with(snapshot, periods, _rule(RuleKind.TEACHER_HOURS, {"min_minutes": 360}))

    candidate = _solve(snapshot, periods)

    assert sum(lesson.period.duration_minutes for lesson in candidate.lessons) == 44 * 60
    assert [row.missing_minutes for row in rule_shortfalls(snapshot, candidate)] == [120]


def test_exactly_twelve_hours_are_placed_in_every_week() -> None:
    snapshot, periods = _school({1: [(SHARED, 48), (OWN, 20)]}, None, weeks=4)
    exactly = _rule(RuleKind.TEACHER_HOURS, {"min_minutes": 720, "max_minutes": 720})
    snapshot = _with(snapshot, periods, exactly)

    for candidate in (_partial(snapshot, periods), _solve(snapshot, periods)):
        assert [minutes for minutes, _ in _taught(snapshot, candidate).values()] == [720] * 4
        assert rule_shortfalls(snapshot, candidate) == ()
