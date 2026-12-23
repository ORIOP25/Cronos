"""Phase 4 S16: the subject_together criterion and the lunch-turn balance."""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import date, time, timedelta

import pytest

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
)
from app.scheduler.domain.candidate_validation import validate_candidate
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
    lunch_turn_allocation,
    measure_priority_metrics,
    priority_cost,
    subject_together_day_measure,
    typical_lesson_minutes,
)
from app.scheduler.domain.priority_value import _gap_minutes
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice
from app.scheduler.domain.rule_primitives import ClassHourRules, SchoolRuleSet
from app.scheduler.domain.serialization import candidate_digest
from app.scheduler.infrastructure import constructive
from app.scheduler.infrastructure.class_day_compaction import _Compaction
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.placement_model import solve_placement
from tests.unit.test_scheduler_buildings_construction_v1 import _marked_only_school

TZ = "Europe/Lisbon"
MONDAY = date(2026, 9, 21)
TURNS = ((750, 810), (810, 870))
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
    class_building_days=(),
    grid_slots=None,
    protected_lessons=(),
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
        unavailable=(),
        lunch_rule=lunch_rule,
        class_building_ids=building_ids or {},
        class_building_days=tuple(class_building_days),
        building_grid=building_ids or {},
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
        rules=SchoolRuleSet.of((), ClassHourRules(lunch_turns=((1, TURNS),))),
        building_ids={class_id: 1 for class_id in class_ids},
        protected_lessons=protected,
    )
    return snapshot, periods, class_ids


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


def _turn_allocation(snapshot, candidate, class_ids):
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
    counts, _choices = lunch_turn_allocation(snapshot, 1, intervals)
    return counts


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


def test_f4_r07_lunch_turn_balance_smaller_difference(monkeypatch, request):
    snapshot, periods, class_ids = _balance_school()

    plain_balance = constructive.balance_lunch_turns
    plain_cost = constructive.LUNCH_TURN_BALANCE_COST
    monkeypatch.setattr(constructive, "balance_lunch_turns", lambda _s, _p, c, _w: c)
    monkeypatch.setattr(constructive, "LUNCH_TURN_BALANCE_COST", 0)
    plain = construct_schedule(snapshot, periods, weights=_levels(0))
    assert plain is not None
    plain_counts = _turn_allocation(snapshot, plain, class_ids)

    monkeypatch.setattr(constructive, "balance_lunch_turns", plain_balance)
    monkeypatch.setattr(constructive, "LUNCH_TURN_BALANCE_COST", plain_cost)
    balanced = construct_schedule(snapshot, periods, weights=_levels(0))
    assert balanced is not None
    balanced_counts = _turn_allocation(snapshot, balanced, class_ids)
    request.node.user_properties.append(("plain_counts", plain_counts))
    request.node.user_properties.append(("balanced_counts", balanced_counts))

    assert validate_candidate(snapshot, balanced).valid
    assert validate_candidate(snapshot, plain).valid
    assert max(plain_counts) - min(plain_counts) > max(balanced_counts) - min(balanced_counts)
    assert max(balanced_counts) - min(balanced_counts) <= 1
