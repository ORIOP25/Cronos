"""Phase 4 S16: the subject_together criterion and the lunch-turn balance."""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import replace
from datetime import date, time, timedelta

import pytest
from ortools.sat.python import cp_model

from app.scheduler.domain.block_shape import AssignmentShape, BlockRules
from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    GridSlot,
    LunchRule,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import local_interval, validate_candidate
from app.scheduler.domain.class_day_gaps import class_day_excess_minutes
from app.scheduler.domain.priorities import (
    CRITERION_KEYS,
    DEFAULT_LEVELS,
    PRIORITY_MULTIPLIERS,
    SCHOOL_CRITERION_KEYS,
    SCHOOL_DEFAULT_LEVELS,
    UNIT_COSTS,
    PriorityWeights,
    school_levels,
    school_priority_weights,
    validate_school_levels,
)
from app.scheduler.domain.priority_metrics import (
    measure_priority_metrics,
    priority_cost,
    subject_together_day_measure,
    subject_together_gain,
    typical_lesson_minutes,
)
from app.scheduler.domain.priority_value import _gap_minutes
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice
from app.scheduler.domain.rule_primitives import ClassHourRules, SchoolRuleSet
from app.scheduler.domain.serialization import candidate_digest
from app.scheduler.infrastructure import search as search_module
from app.scheduler.infrastructure.annual_model import STATUS_INCONCLUSIVE, AnnualPlan
from app.scheduler.infrastructure.class_day_compaction import _Compaction, compact_class_days
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.placement_model import (
    _AssignmentScope,
    _ScopeState,
    _subject_together_expression,
    _WindowScope,
    solve_placement,
)
from app.scheduler.lab.recovery import laboratory_policy
from tests.unit.test_scheduler_buildings_construction_v1 import _marked_only_school

TZ = "Europe/Lisbon"
MONDAY = date(2026, 9, 21)
TURNS = ((750, 810), (810, 870))
BALANCE_TURNS = ((750, 810), (820, 880))
ONE_HOUR = 60
BUILDING_ONE_FALLBACK = 1


def _clock(minute: int) -> time:
    return time(minute // 60, minute % 60)


def _period(day: date, start_minute: int, minutes: int = 60, *, building_id=None):
    return normalize_period(
        day,
        _clock(start_minute),
        _clock(start_minute + minutes),
        TZ,
        building_id=building_id,
    )


def _assignment(
    identity: int,
    class_ids: tuple[int, ...] = (1,),
    *,
    teacher_id: int | None = None,
    subject_id: int | None = None,
    minutes: int = 60,
) -> Assignment:
    return Assignment(
        identity,
        class_ids,
        subject_id or identity,
        teacher_id or identity,
        frozenset({100 + identity}),
        (ModuleRequirement(identity * 10, 1, minutes),),
    )


def _lesson(identity: int, assignment_id: int, period, room_id: int = 101) -> ScheduledLesson:
    return ScheduledLesson(
        identity,
        assignment_id,
        period,
        room_id,
        period.duration_minutes,
        (ModuleSlice(identity, assignment_id * 10, 0, period.duration_minutes),),
    )


def _snapshot(
    assignments,
    periods,
    *,
    rules: SchoolRuleSet | None = None,
    lunch_rule: LunchRule | None = None,
    building_ids=None,
    building_grid=None,
    class_building_days=(),
    grid_slots=None,
    protected_lessons=(),
    unavailable=(),
) -> PlanningSnapshot:
    days = tuple(sorted({period.school_date for period in periods}))
    slots = (
        tuple(grid_slots)
        if grid_slots is not None
        else tuple(
            sorted(
                {
                    GridSlot(
                        period.school_date.weekday(),
                        period.start_local,
                        period.end_local,
                        period.building_id,
                    )
                    for period in periods
                },
                key=lambda slot: (slot.day_of_week, slot.start_local, slot.building_id or 0),
            )
        )
    )
    end = days[-1] if days else MONDAY
    return PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=days[0] if days else MONDAY,
        preferred_end_date=end,
        hard_end_date=end,
        timezone_name=TZ,
        grid_slots=slots,
        assignments=tuple(assignments),
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=tuple(unavailable),
        lunch_rule=lunch_rule,
        class_building_ids=building_ids or {},
        class_building_days=tuple(class_building_days),
        building_grid=building_grid if building_grid is not None else (building_ids or {}),
        protected_lessons=tuple(protected_lessons),
        room_building=(
            {
                room: (building_ids or {}).get(assignment.class_ids[0], BUILDING_ONE_FALLBACK)
                for assignment in assignments
                for room in assignment.eligible_room_ids
            }
            if building_ids
            else {}
        ),
        school_rules=rules,
    )


def _levels(subject_together: int, **changes) -> PriorityWeights:
    levels = {key: 0 for key in CRITERION_KEYS}
    levels.update(finish_early=4, subject_together=subject_together)
    levels.update(changes)
    return PriorityWeights(levels)


def test_subject_together_counts_extra_runs_and_two_shifts_without_a_second_definition():
    days = (MONDAY,)
    periods = (
        _period(days[0], 680),
        _period(days[0], 750),
        _period(days[0], 820),
        _period(days[0], 890),
        _period(days[0], 960),
    )
    rules = SchoolRuleSet.of((), ClassHourRules(lunch_turns=((1, TURNS),)))
    assignment = _assignment(1, (1,))
    snapshot = _snapshot(
        (assignment,),
        periods,
        rules=rules,
        building_ids={1: 1},
    )

    # 11:20 and 14:50 span the two free lunch turns with no other grid hour between.
    assert subject_together_day_measure(snapshot, 1, 1, days[0], ((680, 740), (890, 950))) == 1
    # Skipping 14:50 adds an extra run, and the day still spans both shifts.
    assert subject_together_day_measure(snapshot, 1, 1, days[0], ((680, 740), (960, 1020))) == 2
    # Two consecutive grid hours are one run in one shift.
    assert subject_together_day_measure(snapshot, 1, 1, days[0], ((890, 950), (960, 1020))) == 0


def test_subject_together_skips_a_hard_single_shift_subject():
    period = _period(MONDAY, 540)
    assignment = _assignment(1)
    rules = SchoolRuleSet.of(
        (),
        block_rules=BlockRules((AssignmentShape(1, single_shift=True),)),
    )
    snapshot = _snapshot(
        (assignment,), (period,), rules=rules, lunch_rule=LunchRule(time(12), time(14), 60)
    )

    assert subject_together_day_measure(snapshot, 1, 1, MONDAY, ((540, 600), (890, 950))) == 0


def test_subject_together_metric_counts_a_joint_lesson_for_each_class():
    day = MONDAY
    morning = _period(day, 540)
    afternoon = _period(day, 890)
    joint = _assignment(1, (1, 2))
    rules = SchoolRuleSet.of((), ClassHourRules(lunch_turns=((1, TURNS),)))
    snapshot = _snapshot(
        (joint,),
        (morning, afternoon),
        rules=rules,
        building_ids={1: 1, 2: 1},
    )
    candidate = CandidateSchedule((_lesson(1, 1, morning), _lesson(2, 1, afternoon)))

    # Both classes share the shifted day, even though there is one lesson of each.
    metrics = measure_priority_metrics(snapshot, candidate)
    assert metrics["subject_together"] == 2


def test_subject_together_gain_credits_a_lesson_before_an_existing_one():
    periods = tuple(_period(MONDAY, start) for start in (540, 600))
    assignment = _assignment(1, minutes=120)
    snapshot = _snapshot((assignment,), periods)

    assert subject_together_gain(snapshot, assignment, periods[0], ((600, 660),)) == 1


def test_subject_together_gain_credits_joining_two_runs_once_per_class():
    periods = tuple(_period(MONDAY, start) for start in (540, 600, 660))
    joint = _assignment(1, (1, 2), minutes=180)
    snapshot = _snapshot((joint,), periods)

    assert subject_together_gain(snapshot, joint, periods[1], ((540, 600), (660, 720))) == 4


def test_stored_levels_without_the_key_read_zero_and_saving_needs_all_keys():
    legacy = {
        key: value for key, value in SCHOOL_DEFAULT_LEVELS.items() if key != "subject_together"
    }
    assert school_levels(legacy)["subject_together"] == 0
    assert school_levels(None)["subject_together"] == 0
    assert school_levels(dict(SCHOOL_DEFAULT_LEVELS))["subject_together"] == 2
    assert school_priority_weights(None).subject_together == 0
    assert school_priority_weights(legacy).subject_together == 0
    assert school_priority_weights(dict(SCHOOL_DEFAULT_LEVELS)).subject_together == 2
    with pytest.raises(ValueError):
        validate_school_levels(legacy)
    assert validate_school_levels(dict(SCHOOL_DEFAULT_LEVELS)) == dict(SCHOOL_DEFAULT_LEVELS)


def test_new_school_default_has_subject_together_at_recommended_level():
    assert SCHOOL_DEFAULT_LEVELS["subject_together"] == 2
    assert DEFAULT_LEVELS["subject_together"] == 2
    assert "subject_together" in SCHOOL_CRITERION_KEYS
    assert list(SCHOOL_CRITERION_KEYS) == [key for key in CRITERION_KEYS if key != "finish_early"]


DIGEST_STARTS = (540, 610, 680, 750, 820, 890)
SINGLE_TURN = ((750, 810),)
PARENT_DIGESTS = {
    0: "ea4acb797bf1ab9a53534ce578442f61bde9d31509d72e826646c2c9a98d5911",
    1: "43d022ffaaaeaa6fd372e902113a4ebc4bc45362af222987fa6efd3d94ac8c23",
    2: "3950b72d8ef9187e9ac061bb35feb19eb9ce264df58853d625513d2557f69a2f",
    3: "f32074fead038dbf9f13e7ec1a73e9e538a39296e52ae3d73d07dbeb3f53c32d",
    4: "0605f7814fd2abdbdc898fbd0f4bf6163b4f6bf580be6edf9ec20d96b9b41a11",
}


def _digest_school(seed: int, turns: str):
    day = MONDAY + timedelta(days=seed % 2)
    periods = tuple(_period(day, start, building_id=1) for start in DIGEST_STARTS)
    assignments = tuple(
        _assignment(
            class_id * 10 + seed,
            (class_id,),
            teacher_id=class_id + seed,
            subject_id=class_id + seed,
            minutes=(1 + (seed + class_id) % 3) * ONE_HOUR,
        )
        for class_id in (1, 2)
    )
    if turns == "one":
        rules = SchoolRuleSet.of((), ClassHourRules(lunch_turns=((1, SINGLE_TURN),)))
    elif turns == "two":
        rules = SchoolRuleSet.of((), ClassHourRules(lunch_turns=((1, TURNS),)))
    else:
        rules = None
    snapshot = _snapshot(
        assignments,
        periods,
        rules=rules,
        building_ids={1: 1, 2: 1},
    )
    return snapshot, periods


def test_digest_at_level_zero_matches_parent_commit_for_seeded_small_schools():
    for seed, expected in PARENT_DIGESTS.items():
        for turns in ("none", "one", "two"):
            snapshot, periods = _digest_school(seed, turns)
            candidate = construct_schedule(snapshot, periods, weights=_levels(0))
            assert candidate is not None
            assert candidate_digest(candidate) == expected, (seed, turns)


def test_one_class_one_subject_three_hours_in_a_day_at_level_two():
    day = MONDAY
    starts = (540, 610, 680, 880)
    periods = tuple(_period(day, start) for start in starts)
    only = _assignment(1, minutes=180)
    snapshot = _snapshot((only,), periods, lunch_rule=LunchRule(time(12), time(14), 60))

    for level in (0, 2):
        candidate = construct_schedule(snapshot, periods, weights=_levels(level))
        assert candidate is not None
        assert validate_candidate(snapshot, candidate).valid
        starts_used = sorted(
            lesson.period.start_local.hour * 60 + lesson.period.start_local.minute
            for lesson in candidate.lessons
        )
        assert starts_used == [540, 610, 680]
        assert (
            subject_together_day_measure(
                snapshot, 1, 1, day, tuple((start, start + 60) for start in starts_used)
            )
            == 0
        )


def test_level_two_keeps_a_subject_together_when_another_subject_competes():
    day = MONDAY
    starts = (540, 610, 680, 880)
    periods = tuple(_period(day, start) for start in starts)
    first = _assignment(1, minutes=180)
    second = _assignment(2, minutes=60)
    snapshot = _snapshot((first, second), periods, lunch_rule=LunchRule(time(12), time(14), 60))

    consecutive = construct_schedule(snapshot, periods, weights=_levels(2))
    ignored = construct_schedule(snapshot, periods, weights=_levels(0))

    assert consecutive is not None and ignored is not None
    assert validate_candidate(snapshot, consecutive).valid
    assert validate_candidate(snapshot, ignored).valid

    def subject_starts(candidate):
        return sorted(
            lesson.period.start_local.hour * 60 + lesson.period.start_local.minute
            for lesson in candidate.lessons
            if lesson.assignment_id == 1
        )

    consecutive_starts = subject_starts(consecutive)
    assert consecutive_starts == [540, 610, 680]
    intervals = tuple((start, start + 60) for start in consecutive_starts)
    assert subject_together_day_measure(snapshot, 1, 1, day, intervals) == 0
    assert (
        subject_together_day_measure(
            snapshot,
            1,
            1,
            day,
            tuple((start, start + 60) for start in subject_starts(ignored)),
        )
        > 0
    )


def test_subject_together_never_removes_an_hour_that_level_zero_places():
    day = MONDAY
    periods = tuple(_period(day, 540 + index * 70) for index in range(6))
    assignment = _assignment(1, minutes=240)
    snapshot = _snapshot((assignment,), periods)

    for level in (0, 2, 4):
        candidate = construct_schedule(snapshot, periods, weights=_levels(level))
        assert candidate is not None
        assert validate_candidate(snapshot, candidate).valid
        assert sum(row.credit_minutes for row in candidate.lessons) == 240


TURN_GRID_STARTS = (540, 610, 680, 750, 820, 890, 960, 1030)


def _balance_school():
    class_ids = tuple(range(1, 21))
    periods = tuple(_period(MONDAY, start, building_id=1) for start in TURN_GRID_STARTS)
    by_start = {start: period for start, period in zip(TURN_GRID_STARTS, periods, strict=True)}
    assignments = []
    protected = []
    lesson_id = 0
    for class_id in class_ids:
        for offset, starts in ((1, (540, 610, 680)), (2, (890,))):
            assignment_id = class_id * 100 + offset
            assignment = _assignment(
                assignment_id,
                (class_id,),
                teacher_id=class_id * 100 + offset,
                subject_id=offset,
                minutes=ONE_HOUR * len(starts),
            )
            assignments.append(
                replace(
                    assignment,
                    eligible_room_ids=frozenset({10000 + assignment_id}),
                )
            )
            for slot, start in enumerate(starts):
                lesson_id += 1
                protected.append(
                    ScheduledLesson(
                        lesson_id,
                        assignment_id,
                        by_start[start],
                        10000 + assignment_id,
                        ONE_HOUR,
                        (ModuleSlice(lesson_id, assignment_id * 10, slot * ONE_HOUR, ONE_HOUR),),
                    )
                )
        extra_id = class_id * 100 + 3
        assignments.append(
            replace(
                _assignment(
                    extra_id,
                    (class_id,),
                    teacher_id=extra_id,
                    subject_id=3,
                    minutes=ONE_HOUR,
                ),
                eligible_room_ids=frozenset({10000 + extra_id}),
            )
        )
    snapshot = _snapshot(
        assignments,
        periods,
        rules=SchoolRuleSet.of((), ClassHourRules(lunch_turns=((1, BALANCE_TURNS),))),
        building_ids={class_id: 1 for class_id in class_ids},
        protected_lessons=protected,
    )
    lessons = list(protected)
    for class_id in class_ids:
        extra_id = class_id * 100 + 3
        extra_lesson_id = 1000 + class_id
        lessons.append(
            ScheduledLesson(
                extra_lesson_id,
                extra_id,
                by_start[750],
                10000 + extra_id,
                ONE_HOUR,
                (ModuleSlice(extra_lesson_id, extra_id * 10, 0, ONE_HOUR),),
            )
        )
    return snapshot, periods, class_ids, CandidateSchedule(tuple(lessons))


def _turn_counts(snapshot, candidate, class_ids, building_id=1):
    turns = snapshot.school_rules.class_hours.turns_for(building_id)
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    intervals = {class_id: [] for class_id in class_ids}
    for lesson in candidate.lessons:
        assignment = assignments[lesson.assignment_id]
        for class_id in assignment.class_ids:
            if class_id in intervals:
                intervals[class_id].append(
                    (
                        lesson.period.start_local.hour * 60 + lesson.period.start_local.minute,
                        lesson.period.end_local.hour * 60 + lesson.period.end_local.minute,
                    )
                )
    counts = [0] * len(turns)
    for class_id in sorted(class_ids):
        rows = tuple(sorted(intervals[class_id]))
        valid = tuple(
            index
            for index, (start, end) in enumerate(turns)
            if not any(left < end and start < right for left, right in rows)
            and any(right <= start for _left, right in rows)
            and any(left >= end for left, _right in rows)
        )
        if not valid:
            continue
        choice = min(valid, key=lambda index: (counts[index], index))
        counts[choice] += 1
    return tuple(counts)


SPLIT_STARTS = (610, 680, 750, 820, 890, 960, 1030)
SPLIT_TURNS = ((750, 810), (820, 880))
SPLIT_LUNCH = LunchRule(time(13, 40), time(16), 60)


def _joint_split_school():
    periods = {start: _period(MONDAY, start, building_id=1) for start in SPLIT_STARTS}
    grid = tuple(periods[start] for start in SPLIT_STARTS)
    joint = _assignment(10, (1, 2), teacher_id=10, subject_id=10, minutes=ONE_HOUR)
    first = _assignment(11, (1,), teacher_id=11, subject_id=11, minutes=ONE_HOUR)
    last = _assignment(12, (1,), teacher_id=12, subject_id=12, minutes=ONE_HOUR)
    protected_assignment = _assignment(13, (2,), teacher_id=10, subject_id=13, minutes=ONE_HOUR)
    protected = _lesson(4, protected_assignment.assignment_id, periods[1030], room_id=113)
    snapshot = _snapshot(
        (joint, first, last, protected_assignment),
        grid,
        rules=SchoolRuleSet.of((), ClassHourRules(lunch_turns=((1, SPLIT_TURNS),))),
        lunch_rule=SPLIT_LUNCH,
        building_ids={1: 1, 2: 1},
        building_grid={1: 1},
        grid_slots=tuple(
            GridSlot(MONDAY.weekday(), _clock(start), _clock(start + ONE_HOUR), 1)
            for start in SPLIT_STARTS
        ),
        protected_lessons=(protected,),
    )
    candidate = CandidateSchedule(
        (
            _lesson(1, first.assignment_id, periods[610], room_id=111),
            _lesson(2, joint.assignment_id, periods[750], room_id=110),
            _lesson(3, last.assignment_id, periods[890], room_id=112),
            protected,
        )
    )
    return snapshot, candidate


def _lessons_per_class_day(snapshot, candidate):
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    counts = Counter()
    for lesson in candidate.lessons:
        for class_id in assignments[lesson.assignment_id].class_ids:
            counts[(class_id, lesson.period.school_date)] += 1
    return counts


def test_priority_cost_prices_subject_together_at_its_level():
    day = MONDAY
    morning = _period(day, 540)
    afternoon = _period(day, 890)
    assignment = _assignment(1)
    snapshot = _snapshot(
        (assignment,),
        (morning, afternoon),
        rules=SchoolRuleSet.of((), ClassHourRules(lunch_turns=((1, TURNS),))),
        building_ids={1: 1},
    )
    candidate = CandidateSchedule((_lesson(1, 1, morning), _lesson(2, 1, afternoon)))
    metrics = measure_priority_metrics(snapshot, candidate)
    selected = _levels(2)

    assert metrics["subject_together"] == 1
    assert priority_cost(
        metrics,
        selected,
        origin=snapshot.origin,
        lesson_minutes=typical_lesson_minutes(snapshot.grid_slots),
    ) == (PRIORITY_MULTIPLIERS[2] * UNIT_COSTS["subject_together"])


def test_subject_together_keeps_placed_minutes_and_the_one_gap_hour_rule():
    for seed in range(20):
        snapshot, periods = _random_school(seed)
        plain = construct_schedule(snapshot, periods, weights=_levels(0))
        focused = construct_schedule(snapshot, periods, weights=_levels(4))
        assert plain is not None and focused is not None
        assert validate_candidate(snapshot, plain).valid
        assert validate_candidate(snapshot, focused).valid
        plain_minutes = sum(row.credit_minutes for row in plain.lessons)
        focused_minutes = sum(row.credit_minutes for row in focused.lessons)
        assert focused_minutes >= plain_minutes
        plain_gaps = _class_day_gap_minutes(snapshot, plain)
        focused_gaps = _class_day_gap_minutes(snapshot, focused)
        for key in set(plain_gaps) | set(focused_gaps):
            if class_day_excess_minutes(plain_gaps.get(key, 0)) == 0:
                assert class_day_excess_minutes(focused_gaps.get(key, 0)) == 0, (seed, key)


def _random_school(seed: int):
    rng = random.Random(seed)
    class_ids = tuple(range(1, rng.randint(2, 4) + 1))
    day_count = rng.randint(2, 4)
    days = [MONDAY + timedelta(days=index) for index in range(day_count)]
    starts = (540, 610, 680, 750)
    periods = tuple(_period(day, start) for day in days for start in starts)
    assignments = []
    identity = 0
    for class_id in class_ids:
        total = rng.randint(1, min(4, len(periods)))
        left = rng.randint(1, total - 1) if total > 1 else 0
        parts = (
            [total]
            if total == 1 or rng.random() < 0.4
            else sorted((left, total - left), reverse=True)
        )
        for index, hours in enumerate(parts, 1):
            identity += 1
            assignments.append(
                _assignment(
                    identity,
                    (class_id,),
                    teacher_id=identity,
                    subject_id=class_id * 10 + index,
                    minutes=hours * ONE_HOUR,
                )
            )
    lunch = LunchRule(time(12), time(14), 60) if seed % 2 else None
    snapshot = _snapshot(assignments, periods, lunch_rule=lunch)
    return snapshot, periods


def _class_day_gap_minutes(snapshot, candidate):
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    intervals: dict[tuple[int, date], list[tuple[int, int]]] = {}
    for lesson in candidate.lessons:
        assignment = assignments[lesson.assignment_id]
        interval = (
            lesson.period.start_local.hour * 60 + lesson.period.start_local.minute,
            lesson.period.end_local.hour * 60 + lesson.period.end_local.minute,
        )
        for class_id in assignment.class_ids:
            intervals.setdefault((class_id, lesson.period.school_date), []).append(interval)
    return {
        key: _gap_minutes(rows, snapshot.day_grid(key[1].weekday()), snapshot.lunch_rule)
        for key, rows in intervals.items()
    }


def test_buildings_with_different_hours_and_a_shared_teacher():
    snapshot, periods = _marked_only_school()
    weighted = replace(snapshot, priority_weights=_levels(2))

    candidate = construct_schedule(weighted, periods, weights=_levels(2))

    assert candidate is not None
    assert validate_candidate(weighted, candidate).valid
    minutes: dict[int, int] = {}
    for lesson in candidate.lessons:
        teacher = weighted.assignment_for(lesson.assignment_id).teacher_id
        minutes[teacher] = minutes.get(teacher, 0) + lesson.credit_minutes
    assert minutes == {201: 360, 202: 360, 203: 240}


def test_compaction_prices_a_move_that_splits_the_same_subject_day():
    day = MONDAY
    periods = tuple(_period(day, hour * 60) for hour in (9, 10, 11, 12, 14))
    by_hour = {hour: period for hour, period in zip((9, 10, 11, 12, 14), periods, strict=True)}
    first = _assignment(1, (1,), teacher_id=1, minutes=120)
    second = _assignment(2, (1,), teacher_id=2, minutes=60)
    third = _assignment(3, (2,), teacher_id=1, minutes=60)
    fourth = _assignment(4, (3,), teacher_id=2, minutes=120)
    snapshot = _snapshot((first, second, third, fourth), periods)
    candidate = CandidateSchedule(
        (
            ScheduledLesson(1, 1, by_hour[9], 101, 60, (ModuleSlice(1, 10, 0, 60),)),
            ScheduledLesson(2, 1, by_hour[10], 101, 60, (ModuleSlice(2, 10, 60, 60),)),
            _lesson(3, 2, by_hour[14], 102),
            _lesson(4, 3, by_hour[11], 103),
            ScheduledLesson(5, 4, by_hour[11], 104, 60, (ModuleSlice(5, 40, 0, 60),)),
            ScheduledLesson(6, 4, by_hour[12], 104, 60, (ModuleSlice(6, 40, 60, 60),)),
        )
    )
    assert validate_candidate(snapshot, candidate).valid
    moved = replace(candidate.lessons[0], period=by_hour[12])
    assignment = snapshot.assignment_for(1)
    ignored = _Compaction(snapshot, candidate, _levels(0), False)
    priced = _Compaction(snapshot, candidate, _levels(2), False)

    assert (
        ignored._subject_together_change(candidate.lessons[0], assignment, (12 * 60, 13 * 60)) == 1
    )
    assert (
        priced._cost_change(candidate.lessons[0], moved, assignment)
        - (ignored._cost_change(candidate.lessons[0], moved, assignment))
        == 2 * UNIT_COSTS["subject_together"]
    )


def test_cp_sat_placement_minimizes_split_subject_days():
    day = MONDAY
    periods = tuple(_period(day, 540 + index * 70) for index in range(4))
    first = _assignment(1, minutes=180)
    second = _assignment(2, minutes=60)
    snapshot = replace(
        _snapshot((first, second), periods),
        priority_weights=_levels(4),
    )

    outcome = solve_placement(
        snapshot,
        periods,
        time_limit_seconds=20,
        num_workers=1,
        random_seed=1,
    )

    assert outcome.candidate is not None
    assert validate_candidate(snapshot, outcome.candidate).valid
    metrics = measure_priority_metrics(snapshot, outcome.candidate)
    assert metrics["subject_together"] == 0


def _flat_lessons(
    layouts, *, starts, teacher_for=None, room_for=None, eligible_for=None, lesson_offset=0
):
    by_start = {start: _period(MONDAY, start, building_id=1) for start in starts}
    assignments = []
    lessons = []
    lesson_id = lesson_offset
    for class_id in sorted(layouts):
        for index, start in enumerate(layouts[class_id], 1):
            assignment_id = class_id * 100 + index
            teacher_id = teacher_for(class_id, start) if teacher_for else assignment_id
            room_id = room_for(class_id, start) if room_for else 100 + assignment_id
            assignment = _assignment(
                assignment_id,
                (class_id,),
                teacher_id=teacher_id,
                subject_id=assignment_id,
                minutes=ONE_HOUR,
            )
            rooms = eligible_for(class_id, start) if eligible_for is not None else None
            assignment = replace(
                assignment,
                eligible_room_ids=frozenset(rooms) if rooms is not None else frozenset({room_id}),
            )
            assignments.append(assignment)
            lesson_id += 1
            lessons.append(_lesson(lesson_id, assignment_id, by_start[start], room_id=room_id))
    return tuple(assignments), tuple(lessons)


def _day_school(assignments, lessons, *, starts, turns, lunch_rule=None):
    class_ids = sorted({class_id for row in assignments for class_id in row.class_ids})
    snapshot = _snapshot(
        assignments,
        tuple(lesson.period for lesson in lessons),
        rules=SchoolRuleSet.of((), ClassHourRules(lunch_turns=((1, turns),))),
        lunch_rule=lunch_rule,
        building_ids={class_id: 1 for class_id in class_ids},
        building_grid={1: 1},
        grid_slots=tuple(
            GridSlot(MONDAY.weekday(), _clock(start), _clock(start + ONE_HOUR), 1)
            for start in starts
        ),
    )
    return snapshot


def _joint_lessons(assignment_row, lesson_ids, room_id, periods, starts):
    offsets = (0, ONE_HOUR, 2 * ONE_HOUR)
    return tuple(
        ScheduledLesson(
            lesson_id,
            assignment_row.assignment_id,
            periods[start],
            room_id,
            ONE_HOUR,
            (ModuleSlice(lesson_id, assignment_row.assignment_id * 10, offset, ONE_HOUR),),
        )
        for lesson_id, start, offset in zip(lesson_ids, starts, offsets, strict=True)
    )


def test_f4_r07_lunch_turn_balance_smaller_difference():
    snapshot, _periods, class_ids, plain = _balance_school()
    plain_counts = _turn_counts(snapshot, plain, class_ids)

    balanced = compact_class_days(snapshot, plain, _levels(0))
    balanced_counts = _turn_counts(snapshot, balanced, class_ids)

    assert validate_candidate(snapshot, plain).valid
    assert validate_candidate(snapshot, balanced).valid
    assert min(plain_counts) == 0
    assert max(plain_counts) - min(plain_counts) > max(balanced_counts) - min(balanced_counts)
    assert max(balanced_counts) - min(balanced_counts) <= 1
    assert _lessons_per_class_day(snapshot, balanced) == _lessons_per_class_day(snapshot, plain)
    before_gaps = _class_day_gap_minutes(snapshot, plain)
    after_gaps = _class_day_gap_minutes(snapshot, balanced)
    for key in set(before_gaps) | set(after_gaps):
        assert after_gaps.get(key, 0) <= before_gaps.get(key, 0)


def test_compaction_balances_each_building_on_its_own_clock():
    monday = MONDAY
    tuesday = MONDAY + timedelta(days=1)
    b1_starts = (540, 610, 680, 750, 820, 890)
    b2_starts = (510, 580, 650, 720, 790, 860)
    layout_by_class = {
        1: (monday, 1, (680, 750, 890)),
        2: (monday, 1, (680, 750, 890)),
        3: (tuesday, 2, (650, 720, 860)),
        4: (tuesday, 2, (650, 720, 860)),
    }
    teacher_by_class = {1: 201, 2: 202, 3: 201, 4: 203}
    slots = []
    slot_periods = []
    for day in (monday, tuesday):
        for building, starts in ((1, b1_starts), (2, b2_starts)):
            for start in starts:
                slots.append(
                    GridSlot(day.weekday(), _clock(start), _clock(start + ONE_HOUR), building)
                )
                slot_periods.append(_period(day, start, building_id=building))
    assignments = []
    lessons = []
    lesson_id = 0
    for class_id, (day, building, starts) in layout_by_class.items():
        room_id = 300 + class_id
        for index, start in enumerate(starts, 1):
            assignment_id = class_id * 10 + index
            assignment = _assignment(
                assignment_id,
                (class_id,),
                teacher_id=teacher_by_class[class_id],
                subject_id=assignment_id,
                minutes=ONE_HOUR,
            )
            assignments.append(replace(assignment, eligible_room_ids=frozenset({room_id})))
            lesson_id += 1
            lessons.append(
                _lesson(
                    lesson_id,
                    assignment_id,
                    _period(day, start, building_id=building),
                    room_id=room_id,
                )
            )
    marked = {
        201: {1: {monday.weekday()}, 2: {tuesday.weekday()}},
        202: {1: {monday.weekday(), tuesday.weekday()}},
        203: {2: {monday.weekday(), tuesday.weekday()}},
    }
    unavailable = tuple(
        Unavailability(UnavailableResource.TEACHER, teacher, period)
        for teacher, building_days in marked.items()
        for period in slot_periods
        if period.school_date.weekday() not in building_days.get(period.building_id, set())
    )
    rules = SchoolRuleSet.of(
        (),
        ClassHourRules(
            lunch_turns=(
                (1, ((750, 810), (820, 880))),
                (2, ((720, 780), (790, 850))),
            )
        ),
    )
    snapshot = _snapshot(
        assignments,
        tuple(lesson.period for lesson in lessons),
        rules=rules,
        building_ids={1: 1, 2: 1, 3: 2, 4: 2},
        building_grid={1: 1, 2: 2},
        grid_slots=tuple(slots),
        unavailable=unavailable,
    )
    candidate = CandidateSchedule(tuple(lessons))
    assert validate_candidate(snapshot, candidate).valid
    assert _turn_counts(snapshot, candidate, (1, 2), building_id=1) == (0, 2)
    assert _turn_counts(snapshot, candidate, (3, 4), building_id=2) == (0, 2)

    compacted = compact_class_days(snapshot, candidate, _levels(0))

    assert validate_candidate(snapshot, compacted).valid
    one = _turn_counts(snapshot, compacted, (1, 2), building_id=1)
    two = _turn_counts(snapshot, compacted, (3, 4), building_id=2)
    assert one == (1, 1)
    assert two == (1, 1)


def test_compaction_balances_a_joint_lesson_for_every_member_class():
    starts = (540, 610, 680, 750, 820, 890)
    periods = {start: _period(MONDAY, start, building_id=1) for start in starts}
    joint = _assignment(10, (1, 2), teacher_id=10, subject_id=10, minutes=3 * ONE_HOUR)
    third = _assignment(11, (3,), teacher_id=11, subject_id=11, minutes=3 * ONE_HOUR)
    fourth = _assignment(12, (4,), teacher_id=12, subject_id=12, minutes=3 * ONE_HOUR)
    lessons = (
        *_joint_lessons(joint, (1, 2, 3), 110, periods, (680, 750, 890)),
        *_joint_lessons(third, (4, 5, 6), 111, periods, (680, 750, 890)),
        *_joint_lessons(fourth, (7, 8, 9), 112, periods, (680, 750, 890)),
    )
    snapshot = _day_school((joint, third, fourth), lessons, starts=starts, turns=BALANCE_TURNS)
    candidate = CandidateSchedule(lessons)
    assert validate_candidate(snapshot, candidate).valid
    assert _turn_counts(snapshot, candidate, (1, 2, 3, 4)) == (0, 4)

    compacted = compact_class_days(snapshot, candidate, _levels(0))

    assert validate_candidate(snapshot, compacted).valid
    assert _turn_counts(snapshot, compacted, (1, 2, 3, 4)) == (2, 2)
    assert _turn_counts(snapshot, compacted, (1, 2)) == (2, 0)
    assert _turn_counts(snapshot, compacted, (3, 4)) == (0, 2)
    assert _lessons_per_class_day(snapshot, compacted) == _lessons_per_class_day(
        snapshot, candidate
    )
    moved = next(row for row in compacted.lessons if row.lesson_id == 2)
    assert moved.period.start_local == _clock(820)


def test_compaction_rejects_a_joint_move_that_does_not_reduce_the_difference():
    starts = (540, 610, 680, 750, 820, 890)
    periods = {start: _period(MONDAY, start, building_id=1) for start in starts}
    joint = _assignment(10, (1, 2), teacher_id=10, subject_id=10, minutes=3 * ONE_HOUR)
    lessons = _joint_lessons(joint, (1, 2, 3), 110, periods, (680, 750, 890))
    snapshot = _day_school((joint,), lessons, starts=starts, turns=BALANCE_TURNS)
    candidate = CandidateSchedule(lessons)
    assert validate_candidate(snapshot, candidate).valid
    assert _turn_counts(snapshot, candidate, (1, 2)) == (0, 2)

    compacted = compact_class_days(snapshot, candidate, _levels(0))

    assert compacted is candidate


def test_compaction_refuses_a_balance_move_that_gives_a_class_a_second_gap():
    starts = (540, 610, 680, 750, 820, 890)
    assignments, lessons = _flat_lessons({1: (610, 750, 890), 2: (610, 750, 890)}, starts=starts)
    snapshot = _day_school(
        assignments,
        lessons,
        starts=starts,
        turns=BALANCE_TURNS,
        lunch_rule=LunchRule(time(13, 30), time(16), 60),
    )
    candidate = CandidateSchedule(lessons)
    assert validate_candidate(snapshot, candidate).valid

    compacted = compact_class_days(snapshot, candidate, _levels(0))

    assert compacted is candidate


def test_compaction_refuses_a_balance_move_that_gives_a_teacher_a_new_gap():
    starts = (540, 610, 680, 750, 820, 890)
    assignments, lessons = _flat_lessons(
        {1: (680, 750, 890), 2: (680, 750, 890)},
        starts=starts,
        teacher_for=lambda class_id, start: class_id * 100 + (0 if start in (680, 750) else 1),
    )
    snapshot = _day_school(assignments, lessons, starts=starts, turns=BALANCE_TURNS)
    candidate = CandidateSchedule(lessons)
    assert validate_candidate(snapshot, candidate).valid

    compacted = compact_class_days(snapshot, candidate, _levels(0))

    assert compacted is candidate


def test_compaction_refuses_a_balance_move_that_changes_the_room():
    starts = (540, 610, 680, 750, 820, 890)
    class_assignments, class_lessons = _flat_lessons(
        {1: (680, 750, 890), 2: (680, 750, 890)},
        starts=starts,
        room_for=lambda class_id, start: (
            (101 if class_id == 1 else 203) if start == 750 else (201 if class_id == 1 else 204)
        ),
        eligible_for=lambda class_id, start: (
            ({101, 102} if class_id == 1 else {203, 205}) if start == 750 else None
        ),
    )
    dummy_assignments, dummy_lessons = _flat_lessons(
        {3: (820,), 4: (820,)},
        starts=starts,
        room_for=lambda class_id, _start: 101 if class_id == 3 else 203,
        lesson_offset=len(class_lessons),
    )
    assignments = class_assignments + dummy_assignments
    lessons = class_lessons + dummy_lessons
    snapshot = _day_school(assignments, lessons, starts=starts, turns=BALANCE_TURNS)
    candidate = CandidateSchedule(lessons)
    assert validate_candidate(snapshot, candidate).valid

    compacted = compact_class_days(snapshot, candidate, _levels(0))

    assert compacted is candidate


def test_compaction_does_not_balance_on_an_update_that_charges_changes():
    starts = (540, 610, 680, 750, 820, 890)
    assignments, lessons = _flat_lessons({1: (680, 750, 890), 2: (680, 750, 890)}, starts=starts)
    snapshot = _day_school(assignments, lessons, starts=starts, turns=BALANCE_TURNS)
    candidate = CandidateSchedule(lessons)
    weights = _levels(0, update_stability=3)
    assert validate_candidate(snapshot, candidate).valid

    balanced = compact_class_days(snapshot, candidate, weights)
    updated = compact_class_days(snapshot, candidate, weights, moves_are_changes=True)

    assert _turn_counts(snapshot, balanced, (1, 2)) == (1, 1)
    assert updated is candidate


def test_compaction_refuses_a_joint_move_that_gives_one_class_a_second_gap_hour():
    snapshot, candidate = _joint_split_school()

    compacted = compact_class_days(snapshot, candidate, _levels(0))

    assert compacted is candidate


def test_compaction_gap_loop_refuses_a_joint_move_paid_for_by_a_teacher_saving():
    snapshot, candidate = _joint_split_school()

    compacted = compact_class_days(snapshot, candidate, _levels(0, teacher_gaps=1))

    assert compacted is candidate


def test_adaptive_joint_search_keeps_the_lunch_balance_out_of_an_update(monkeypatch):
    snapshot, periods, class_ids, plain = _balance_school()
    snapshot = replace(
        snapshot,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        priority_weights=_levels(0),
    )
    broken = replace(plain.lessons[-1], room_id=999)
    baseline = CandidateSchedule((*plain.lessons[:-1], broken))
    assert not validate_candidate(snapshot, baseline).valid
    monkeypatch.setattr(search_module, "construct_schedule", lambda *_a, **_k: plain)
    monkeypatch.setattr(
        search_module,
        "plan_annual_quotas",
        lambda *_a, **_k: AnnualPlan(STATUS_INCONCLUSIVE, None, None, None, 0, False, 0.0, {}),
    )

    outcome = search_module.search_adaptive_schedule(
        snapshot,
        periods,
        baseline,
        laboratory_policy(snapshot),
        time_limit_seconds=10,
    )

    assert outcome.status == "COMPLETE"
    assert outcome.candidate is not None
    assert validate_candidate(snapshot, outcome.candidate).valid
    assert _turn_counts(snapshot, outcome.candidate, class_ids) == (0, len(class_ids))


@pytest.mark.parametrize(
    "rules",
    [
        None,
        SchoolRuleSet.of((), ClassHourRules(lunch_turns=((1, ((750, 810),)),))),
        SchoolRuleSet.of((), ClassHourRules(max_day_minutes=480)),
    ],
)
def test_compaction_keeps_the_same_candidate_without_two_lunch_turns(rules):
    starts = (540, 610, 680, 750, 820, 890)
    assignments, lessons = _flat_lessons({1: (680,), 2: (680,)}, starts=starts)
    snapshot = _snapshot(
        assignments,
        tuple(lesson.period for lesson in lessons),
        rules=rules,
        building_ids={1: 1, 2: 1},
        building_grid={1: 1},
        grid_slots=tuple(
            GridSlot(MONDAY.weekday(), _clock(start), _clock(start + ONE_HOUR), 1)
            for start in starts
        ),
    )
    candidate = CandidateSchedule(lessons)
    assert validate_candidate(snapshot, candidate).valid

    compacted = compact_class_days(snapshot, candidate, _levels(0))

    assert compacted is candidate


PARITY_STARTS = (540, 610, 680, 750, 810, 870)
PARITY_LUNCH = LunchRule(time(12), time(14), 60)
PARITY_PRICE = PRIORITY_MULTIPLIERS[1] * UNIT_COSTS["subject_together"]


def _parity_school(
    assignment,
    *,
    rules=None,
    lunch_rule=None,
    protected=(),
    variable_starts=PARITY_STARTS,
):
    grid = tuple(_period(MONDAY, start, building_id=1) for start in PARITY_STARTS)
    periods = tuple(_period(MONDAY, start, building_id=1) for start in variable_starts)
    snapshot = _snapshot(
        (assignment,),
        grid,
        rules=rules,
        lunch_rule=lunch_rule,
        building_ids={class_id: 1 for class_id in assignment.class_ids},
        building_grid={1: 1},
        protected_lessons=protected,
    )
    return replace(snapshot, priority_weights=_levels(1)), periods, grid


def _parity_value(snapshot, assignment, periods, chosen):
    model = cp_model.CpModel()
    scope = _WindowScope(
        week=None,
        periods=periods,
        assignments={
            assignment.assignment_id: _AssignmentScope(
                assignment=assignment,
                periods=periods,
                groups=None,
                credit_target=0,
                waste_target=None,
                final_periods=(),
                last_window=False,
            )
        },
        completing_classes=assignment.class_ids,
        protected_days={},
    )
    state = _ScopeState(model=model, snapshot=snapshot, scope=scope)
    state.assignment_by_id = {assignment.assignment_id: assignment}
    for period in periods:
        state.x[(assignment.assignment_id, period)] = model.NewBoolVar("x")
    expression = _subject_together_expression(state)
    for period in periods:
        model.Add(state.x[(assignment.assignment_id, period)] == int(period in chosen))
    if expression is None:
        return 0
    if type(expression) is int:
        return expression
    value = model.NewIntVar(0, 1_000_000, "measure")
    model.Add(value == expression)
    solver = cp_model.CpSolver()
    assert solver.Solve(model) == cp_model.OPTIMAL
    return solver.Value(value)


def _assert_parity(snapshot, assignment, periods, protected=()):
    facts = tuple(local_interval(lesson.period) for lesson in protected)
    for mask in range(1 << len(periods)):
        chosen = tuple(periods[index] for index in range(len(periods)) if mask >> index & 1)
        intervals = (*(local_interval(period) for period in chosen), *facts)
        ordered = sorted(intervals)
        if any(left[1] > right[0] for left, right in zip(ordered, ordered[1:], strict=False)):
            continue  # A teacher never gives two lessons at once.
        expected = sum(
            subject_together_day_measure(
                snapshot, assignment.assignment_id, class_id, MONDAY, intervals
            )
            for class_id in assignment.class_ids
        )
        actual = _parity_value(snapshot, assignment, periods, set(chosen))
        assert actual == PARITY_PRICE * expected, (mask, intervals, actual, expected)


def test_exact_subject_together_matches_the_domain_for_every_subset():
    assignment = _assignment(1, (1,), teacher_id=1, subject_id=1)
    two_turns = SchoolRuleSet.of((), ClassHourRules(lunch_turns=((1, TURNS),)))
    for rules, lunch_rule in ((None, None), (None, PARITY_LUNCH), (two_turns, None)):
        snapshot, periods, _grid = _parity_school(assignment, rules=rules, lunch_rule=lunch_rule)
        _assert_parity(snapshot, assignment, periods)


def test_exact_subject_together_counts_a_protected_lesson_as_a_fact():
    assignment = _assignment(1, (1,), teacher_id=1, subject_id=1)
    two_turns = SchoolRuleSet.of((), ClassHourRules(lunch_turns=((1, TURNS),)))
    grid = tuple(_period(MONDAY, start, building_id=1) for start in PARITY_STARTS)
    protected = (_lesson(1, 1, grid[3]),)
    snapshot, periods, _grid = _parity_school(
        assignment,
        rules=two_turns,
        protected=protected,
        variable_starts=tuple(start for index, start in enumerate(PARITY_STARTS) if index != 3),
    )
    _assert_parity(snapshot, assignment, periods, protected)


def test_exact_subject_together_matches_the_domain_for_a_joint_lesson():
    joint = _assignment(1, (1, 2), teacher_id=1, subject_id=1)
    two_turns = SchoolRuleSet.of((), ClassHourRules(lunch_turns=((1, TURNS),)))
    snapshot, periods, _grid = _parity_school(joint, rules=two_turns)
    _assert_parity(snapshot, joint, periods)


def test_exact_subject_together_ignores_given_block_hours():
    assignment = _assignment(1, (1,), teacher_id=1, subject_id=1)
    rules = SchoolRuleSet.of(
        (),
        block_rules=BlockRules(
            (),
            given=((1, MONDAY, PARITY_STARTS[3], PARITY_STARTS[3] + 60),),
        ),
    )
    snapshot, periods, _grid = _parity_school(assignment, rules=rules)
    _assert_parity(snapshot, assignment, periods)


def test_exact_subject_together_counts_a_protected_lesson_outside_the_grid():
    assignment = _assignment(1, (1,), teacher_id=1, subject_id=1)
    outside = _period(MONDAY, 740, 10, building_id=1)
    protected = (_lesson(1, 1, outside, room_id=101),)
    snapshot, periods, _grid = _parity_school(assignment, protected=protected)
    _assert_parity(snapshot, assignment, periods, protected)


@pytest.mark.parametrize(("start", "minutes"), ((740, 10), (570, 60), (640, 60)))
@pytest.mark.parametrize("lunch_rule", (None, PARITY_LUNCH))
def test_exact_subject_together_prices_editable_hours_outside_the_class_grid(
    start, minutes, lunch_rule
):
    assignment = _assignment(1, (1,), teacher_id=1, subject_id=1)
    snapshot, periods, _grid = _parity_school(assignment, lunch_rule=lunch_rule)
    outside = _period(MONDAY, start, minutes, building_id=1)
    _assert_parity(snapshot, assignment, (*periods, outside))
