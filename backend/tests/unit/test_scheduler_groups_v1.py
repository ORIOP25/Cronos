"""Student groups (Phase 4 S21): their hours are chosen before the timetable search."""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import replace
from datetime import time, timedelta
from itertools import combinations
from time import monotonic
from types import SimpleNamespace

import pytest

from app.scheduler.domain.candidate import (
    LunchRule,
    SchedulingStrategy,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import validate_candidate
from app.scheduler.domain.capacity import residual_minutes
from app.scheduler.domain.class_day_shape import ShortDay
from app.scheduler.domain.group_slots import (
    GroupClass,
    StudentGroupNeed,
    linked_units,
    plan_groups,
    with_group_missing,
)
from app.scheduler.domain.role_capacity import iso_week_of
from app.scheduler.domain.rule_primitives import (
    AssignmentBlock,
    ClassHourRules,
    SchoolRuleSet,
    SimultaneousLimit,
)
from app.scheduler.domain.rule_shortfalls import rule_shortfalls
from app.scheduler.domain.school_rules import RuleKind, RuleTarget, SchoolRule, TargetKind
from app.scheduler.domain.serialization import snapshot_from_dict, snapshot_to_dict
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.recovery_construction import construct_recovery
from app.scheduler.infrastructure.rule_translation import (
    LessonScope,
    RuleScope,
    subject_window_hours,
)
from app.scheduler.infrastructure.snapshot import _group_needs, _need_row
from tests.unit.test_scheduler_buildings_construction_v1 import (
    ORIGIN,
    _assignment,
    _lesson,
    _period,
    _slots,
    _snapshot,
)

NINE, TEN, ELEVEN, TWELVE = time(9), time(10), time(11), time(12)
# Two buildings with different hours: the second one starts half an hour earlier.
HOURS = {
    None: ((NINE, TEN), (TEN, ELEVEN), (ELEVEN, TWELVE), (TWELVE, time(13))),
    1: ((NINE, time(10)), (time(10, 10), time(11, 10)), (time(11, 20), time(12, 20))),
    2: ((time(8, 30), time(9, 30)), (time(9, 40), time(10, 40)), (time(10, 50), time(11, 50))),
}


def _calendar(weeks=3, buildings=(None,), hours=HOURS):
    return tuple(
        _period(ORIGIN + timedelta(weeks=week, days=day), start, end, building_id=building)
        for week in range(weeks)
        for day in range(5)
        for building in buildings
        for start, end in hours[building]
    )


def _school(assignments, *, periods=None, **changes):
    periods = periods or _calendar()
    end = max(row.school_date for row in periods)
    snapshot = _snapshot(
        assignments,
        slots=_slots(*periods),
        preferred_end_date=end,
        hard_end_date=end,
        **changes,
    )
    return snapshot, periods


def _need(*classes, group_id=1, teacher_id=209, room_id=309, minutes=120, per_day=1, **changes):
    values = {
        "group_id": group_id,
        "teacher_id": teacher_id,
        "room_id": room_id,
        "sentence": f"Grupo {group_id}",
        "weekly_minutes": minutes,
        "lessons_per_day": per_day,
        "starts_on": None,
        "ends_on": None,
        "subject_id": 101,
        "classes": tuple(
            row if isinstance(row, GroupClass) else GroupClass(*row) for row in classes
        ),
    }
    values.update(changes)
    return StudentGroupNeed(**values)


def _unit(identity, class_id, *, minutes=360, subject_id=101, teacher=None, room=None, ids=None):
    return _assignment(
        identity,
        class_ids=ids or (class_id,),
        teacher_id=teacher or 200 + identity,
        room_ids=frozenset({room or 300 + identity}),
        subject_id=subject_id,
        module_id=identity,
        minutes=minutes,
    )


def _generate(snapshot, periods):
    candidate = construct_schedule(snapshot, periods, allow_partial=True, deadline=monotonic() + 60)
    return _valid(snapshot, candidate)


def _update(snapshot, periods):
    updated = replace(snapshot, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY)
    candidate = construct_recovery(updated, periods, allow_partial=True, deadline=monotonic() + 60)
    return _valid(updated, candidate)


def _valid(snapshot, candidate):
    report = validate_candidate(snapshot, candidate)
    assert report.valid, [row.message for row in report.violations[:5]]
    return candidate


def _lessons(snapshot):
    return snapshot.school_rules.group_lessons if snapshot.school_rules else ()


def _times(candidate, *assignment_ids):
    return {
        (row.period.start_utc, row.period.end_utc)
        for row in candidate.lessons
        if row.assignment_id in assignment_ids
    }


def _overlapping(snapshot, candidate, class_id, linked=()):
    """Lessons of the class, other than the linked units, during a group lesson of it."""
    return [
        lesson
        for lesson in candidate.lessons
        for group in _lessons(snapshot)
        if class_id in group.class_ids
        and class_id in snapshot.assignment_for(lesson.assignment_id).class_ids
        and lesson.assignment_id not in linked
        and lesson.period.overlaps(group.period)
    ]


def test_linked_units_put_a_predecessor_first() -> None:
    units = (_unit(1, 10), _unit(2, 10), _unit(3, 11))

    assert linked_units(units, ((2, 1),), 10, 101) == (2, 1)
    assert linked_units(units, (), 12, 101) == ()


def test_the_loaded_group_becomes_a_need_and_a_rename_changes_nothing() -> None:
    group = SimpleNamespace(
        id=1,
        name="Inglês A",
        teacher_id=209,
        room_id=309,
        subject_id=101,
        weekly_minutes=120,
        lessons_per_day=1,
        starts_on=None,
        ends_on=ORIGIN,
        classes=[
            SimpleNamespace(class_id=11, linked=False),
            SimpleNamespace(class_id=10, linked=True),
        ],
    )
    directory = {
        (TargetKind.SUBJECT, 101): SimpleNamespace(name="Inglês"),
        (TargetKind.CLASS, 10): SimpleNamespace(name="10A"),
    }

    (need,) = _group_needs([group], directory, (_unit(1, 10),), ())
    group.name = "Outro"
    (renamed,) = _group_needs([group], directory, (_unit(1, 10),), ())

    assert need.sentence == "Grupo «Inglês A»: 2 horas por semana"
    assert need.classes == (
        GroupClass(10, (1,), f"{need.sentence}, Inglês ao mesmo tempo na turma 10A"),
        GroupClass(11),
    )
    assert _need_row(need) == _need_row(renamed)


def test_a_school_without_groups_keeps_the_same_snapshot() -> None:
    snapshot, periods = _school((_unit(1, 10),))

    assert plan_groups(snapshot, (), periods) is snapshot
    assert snapshot.school_rules is None


def test_r19_four_classes_have_the_linked_subject_with_the_group() -> None:
    units = [_unit(row, 9 + row) for row in (1, 2, 3, 4)]
    others = [_unit(row + 4, 9 + row, subject_id=102) for row in (1, 2, 3, 4)]
    need = _need(*((9 + row, (row,)) for row in (1, 2, 3, 4)))
    snapshot, periods = _school((*units, *others))

    planned = plan_groups(snapshot, (need,), periods)
    candidate = _generate(planned, periods)

    assert len(_lessons(planned)) == 6  # twice a week, three weeks
    for group in _lessons(planned):
        assert group.room_id == 309 and group.class_ids == (10, 11, 12, 13)
        for row in (1, 2, 3, 4):
            assert (group.period.start_utc, group.period.end_utc) in _times(candidate, row)
    for row in (1, 2, 3, 4):
        assert _overlapping(planned, candidate, 9 + row, (row,)) == []
    assert not candidate.unplaced
    assert rule_shortfalls(planned, candidate) == ()


def test_r21_a_joint_lesson_of_the_linked_subject_is_one_request() -> None:
    joint = _unit(1, 10, ids=(10, 11))
    units = (joint, _unit(2, 12))
    need = _need((10, (1,)), (11, (1,)), (12, (2,)))
    snapshot, periods = _school(units)

    planned = plan_groups(snapshot, (need,), periods)
    candidate = _generate(planned, periods)

    first = _lessons(planned)[0]
    pins = [
        pin
        for pin in planned.school_rules.pins
        if pin.periods[0].start_utc == first.period.start_utc
    ]
    assert sorted(pin.assignment_ids for pin in pins) == [(1,), (2,)]
    for group in _lessons(planned):
        assert (group.period.start_utc, group.period.end_utc) in _times(candidate, 1)


@pytest.mark.parametrize("ends_early", [True, False], ids=["subject ends", "no unit"])
def test_r40_a_class_without_the_linked_subject_has_nothing_at_that_hour(ends_early) -> None:
    units = [_unit(1, 10), _unit(3, 11, subject_id=102)]
    if ends_early:
        units.append(_unit(2, 11, minutes=60))
    need = _need((10, (1,)), (11, (2,) if ends_early else ()))
    snapshot, periods = _school(tuple(units))

    planned = plan_groups(snapshot, (need,), periods)
    candidate = _generate(planned, periods)

    assert len(_lessons(planned)) == 6
    assert _overlapping(planned, candidate, 11, (2,)) == []
    assert not candidate.unplaced
    assert rule_shortfalls(planned, candidate) == ()


def test_no_lesson_of_an_unlinked_class_overlaps_the_group() -> None:
    units = (_unit(1, 10), _unit(2, 11, subject_id=102, minutes=600))
    snapshot, periods = _school(units)

    planned = plan_groups(snapshot, (_need((10, (1,)), (11, ())),), periods)
    candidate = _generate(planned, periods)

    assert _overlapping(planned, candidate, 11) == []


def test_two_lessons_on_one_day_are_consecutive() -> None:
    snapshot, periods = _school((_unit(1, 10),))

    planned = plan_groups(snapshot, (_need((10, ()), per_day=2, minutes=180),), periods)

    by_day = Counter(row.period.school_date for row in _lessons(planned))
    assert sorted(by_day.values()) == [1, 1, 1, 2, 2, 2]
    for day, count in by_day.items():
        rows = [row.period for row in _lessons(planned) if row.period.school_date == day]
        assert count == 1 or rows[0].end_utc == rows[1].start_utc


def test_a_week_with_a_holiday_asks_only_what_fits() -> None:
    """One open day in the last week: one lesson, nothing missing."""
    snapshot, periods = _school(
        (_unit(1, 10),),
        blocked_dates=frozenset(ORIGIN + timedelta(weeks=2, days=day) for day in range(1, 5)),
    )

    planned = plan_groups(snapshot, (_need((10, ())),), periods)

    assert len(_lessons(planned)) == 5
    assert planned.school_rules.group_missing == ()


# ------------------------------------------------------------------ buildings


def _two_buildings(*, linked_both=False, **changes):
    """Teacher 201 works in both buildings and has marks only in the first one."""
    units = (
        _unit(1, 10, teacher=201, room=301),
        _unit(2, 11, teacher=201, room=302, subject_id=102),
    )
    periods = _calendar(buildings=(1, 2))
    marks = tuple(
        Unavailability(UnavailableResource.TEACHER, 201, row)
        for row in periods
        if row.building_id == 1 and row.school_date.weekday() < 3
    )
    return _school(
        units,
        periods=periods,
        unavailable=marks,
        class_building_ids={10: 1, 11: 2},
        room_building={301: 1, 302: 2, 309: 1},
        building_grid={1: 1, 2: 2},
        travel_minutes=30,
        **changes,
    )


def test_a_linked_group_follows_the_hours_of_its_class_building() -> None:
    snapshot, periods = _two_buildings()

    planned = plan_groups(snapshot, (_need((10, (1,))),), periods)
    candidate = _generate(planned, periods)

    starts = {start for start, _end in HOURS[1]}
    for group in _lessons(planned):
        assert group.period.start_local in starts and group.period.building_id == 1
        assert group.period.school_date.weekday() >= 3  # the teacher of the class is marked
        assert (group.period.start_utc, group.period.end_utc) in _times(candidate, 1)


def test_the_group_teacher_has_the_travel_time_free() -> None:
    snapshot, periods = _two_buildings()

    planned = plan_groups(snapshot, (_need((10, ()), teacher_id=201),), periods)
    candidate = _generate(planned, periods)

    assert len(_lessons(planned)) == 6
    for group in _lessons(planned):
        for lesson in candidate.lessons:
            if lesson.period.school_date != group.period.school_date:
                continue
            owner = snapshot.assignment_for(lesson.assignment_id)
            if owner.teacher_id != 201:
                continue
            travel = timedelta(minutes=30 if lesson.room_id == 302 else 0)
            assert not (
                lesson.period.start_utc < group.period.end_utc + travel
                and group.period.start_utc - travel < lesson.period.end_utc
            )


def test_linked_classes_with_no_common_hour_leave_the_hours_missing() -> None:
    snapshot, periods = _two_buildings()

    planned = plan_groups(snapshot, (_need((10, (1,)), (11, (2,))),), periods)

    assert _lessons(planned) == ()
    assert planned.school_rules.group_missing == (("Grupo 1", 360),)
    (row,) = rule_shortfalls(planned, _generate(planned, periods))
    assert (row.rule_id, row.sentence, row.missing_minutes) == (None, "Grupo 1", 360)


# ------------------------------------------------------------------ prohibitions and updates


def _limit(periods, *assignment_ids, maximum=2):
    return SimultaneousLimit(
        assignment_ids,
        tuple({row.school_date for row in periods}),
        maximum,
        subject_ids=(101,),
    )


def test_the_simultaneous_limit_refuses_the_group() -> None:
    units = (_unit(1, 10), _unit(2, 11))
    periods = _calendar()
    need = _need((10, (1,)), (11, (2,)))
    refused, _ = _school(
        units, school_rules=SchoolRuleSet.of((), simultaneous_limits=(_limit(periods, 1, 2),))
    )
    allowed, _ = _school(
        units,
        school_rules=SchoolRuleSet.of((), simultaneous_limits=(_limit(periods, 1, 2, maximum=3),)),
    )

    planned = plan_groups(refused, (need,), periods)

    assert _lessons(planned) == () and planned.school_rules.group_missing
    _generate(planned, periods)
    counted = plan_groups(allowed, (need,), periods)
    (limit,) = counted.school_rules.simultaneous_limits
    assert len(limit.given) == len(_lessons(counted)) == 6
    _generate(counted, periods)


def test_a_prohibition_wins_over_the_group() -> None:
    periods = _calendar()
    blocks = tuple(AssignmentBlock(2, row) for row in periods if row.school_date.weekday() < 3)
    marks = tuple(
        Unavailability(UnavailableResource.TEACHER, 209, row)
        for row in periods
        if row.start_local < ELEVEN
    )
    snapshot, _ = _school(
        (_unit(1, 10), _unit(2, 11, subject_id=102)),
        unavailable=marks,
        school_rules=SchoolRuleSet.of(blocks),
    )

    planned = plan_groups(snapshot, (_need((10, ()), (11, ())),), periods)

    assert len(_lessons(planned)) == 6
    assert all(row.period.start_local >= ELEVEN for row in _lessons(planned))
    # Class 11 has every lesson forbidden on Monday to Wednesday: the group keeps off those.
    assert {row.period.school_date.weekday() for row in _lessons(planned)} == {3, 4}


def test_an_update_keeps_the_group_and_moves_the_published_lesson_it_covers() -> None:
    units = (_unit(1, 10), _unit(2, 11, subject_id=102))
    snapshot, periods = _school(units)
    need = _need((10, ()))
    first = plan_groups(snapshot, (need,), periods)
    covered = _lessons(first)[0].period
    baseline = replace(snapshot, baseline_lessons=(_lesson(1, 1, covered),))

    planned = plan_groups(baseline, (need,), periods, published=_lessons(first))
    candidate = _update(planned, periods)

    assert _lessons(planned) == _lessons(first)
    assert _overlapping(planned, candidate, 10) == []


@pytest.mark.parametrize("other_hour", [True, False])
def test_the_group_uses_the_lunch_hour_only_when_nothing_else_is_free(other_hour) -> None:
    def free(row):
        day, start = row.school_date.weekday(), row.start_local
        return (day, start) == (0, TWELVE) or (other_hour and (day, start) == (1, TEN))

    periods = _calendar()
    marks = tuple(
        Unavailability(UnavailableResource.TEACHER, 209, row) for row in periods if not free(row)
    )
    snapshot, _ = _school(
        (_unit(1, 10),), unavailable=marks, lunch_rule=LunchRule(TWELVE, time(13), 60)
    )

    planned = plan_groups(snapshot, (_need((10, ()), minutes=60),), periods)

    assert [row.period.start_local for row in _lessons(planned)] == [
        TEN if other_hour else TWELVE
    ] * 3


def test_a_group_that_is_not_planned_any_more_keeps_the_lessons_it_already_gave() -> None:
    snapshot, periods = _school((_unit(1, 10), _unit(2, 11, subject_id=102)))
    published = _lessons(plan_groups(snapshot, (_need((10, ())),), periods))
    week = frozenset(ORIGIN + timedelta(days=day) for day in range(7))
    later = replace(snapshot, protected_dates=week)

    planned = plan_groups(later, (), periods, published=published)
    candidate = _update(planned, periods)

    assert _lessons(planned) == tuple(row for row in published if row.period.school_date in week)
    assert _lessons(planned) and _overlapping(planned, candidate, 10) == []


def test_the_new_facts_survive_serialization() -> None:
    units = (_unit(1, 10), _unit(2, 11))
    snapshot, periods = _school(units)

    planned = plan_groups(snapshot, (_need((10, (1,)), (11, ())),), periods)
    restored = snapshot_from_dict(snapshot_to_dict(planned))

    assert snapshot_to_dict(restored) == snapshot_to_dict(planned)
    assert restored.school_rules.group_lessons == planned.school_rules.group_lessons


# ------------------------------------------------------------------ what was chosen stays


def test_the_chosen_lessons_keep_a_proposal_valid_when_the_clock_advances() -> None:
    snapshot, periods = _school((_unit(1, 10), _unit(2, 11, subject_id=102, minutes=600)))
    needs = (_need((10, (1,)), (11, ())),)
    early = _period(ORIGIN, time(7), time(8)).start_utc
    planned = plan_groups(replace(snapshot, now_utc=early), needs, periods)
    candidate = _generate(planned, periods)

    later = replace(snapshot, now_utc=_period(ORIGIN, TEN, ELEVEN).start_utc)
    again = plan_groups(later, needs, periods, chosen=_lessons(planned))

    assert _lessons(again) == _lessons(planned)
    assert again.school_rules.group_missing == ()
    _valid(replace(again, now_utc=early), candidate)


def test_the_missing_hours_of_the_generation_stay_with_its_chosen_lessons() -> None:
    snapshot, periods = _two_buildings()
    needs = (_need((10, (1,)), (11, (2,))),)
    generated = plan_groups(snapshot, needs, periods)
    fresh = plan_groups(snapshot, needs, periods, chosen=_lessons(generated))

    kept = with_group_missing(fresh, generated)

    assert kept.school_rules.group_missing == (("Grupo 1", 360),)


def _overlap_between_groups(planned):
    rows = _lessons(planned)
    return [
        (first, second)
        for first, second in combinations(rows, 2)
        if first.period.overlaps(second.period)
    ]


@pytest.mark.parametrize("group_teacher", [208, 201], ids=["linked units", "group teacher"])
def test_two_groups_never_ask_one_teacher_for_two_lessons(group_teacher) -> None:
    other = 201 if group_teacher == 208 else 202
    units = (_unit(1, 10, teacher=201), _unit(2, 11, teacher=other))
    needs = (
        _need((10, (1,))),
        _need((11, (2,)), group_id=2, teacher_id=group_teacher, room_id=308),
    )
    snapshot, periods = _school(units)

    planned = plan_groups(snapshot, needs, periods)

    assert len(_lessons(planned)) == 12
    assert _overlap_between_groups(planned) == []
    assert rule_shortfalls(planned, _generate(planned, periods)) == ()


def test_one_joint_lesson_serves_two_groups_at_one_time() -> None:
    needs = (_need((10, (1,))), _need((11, (1,)), group_id=2, teacher_id=208, room_id=308))
    snapshot, periods = _school((_unit(1, 10, ids=(10, 11)),))

    planned = plan_groups(snapshot, needs, periods)

    assert len(_overlap_between_groups(planned)) == 6


def test_one_group_cannot_link_two_lessons_of_one_teacher() -> None:
    units = (_unit(1, 10, teacher=201), _unit(2, 11, teacher=201))
    snapshot, periods = _school(units)

    planned = plan_groups(snapshot, (_need((10, (1,)), (11, (2,))),), periods)

    assert _lessons(planned) == ()
    assert planned.school_rules.group_missing == (("Grupo 1", 360),)


def test_the_travel_time_never_blocks_the_linked_unit_in_the_other_hour_of_a_pair() -> None:
    snapshot, periods = _school(
        (_unit(1, 10),),
        periods=_calendar(buildings=(1, 2)),
        class_building_ids={10: 1},
        room_building={301: 1, 309: 2},
        building_grid={1: 1, 2: 2},
        travel_minutes=30,
    )

    planned = plan_groups(snapshot, (_need((10, (1,)), per_day=2),), periods)
    candidate = _generate(planned, periods)

    assert len(_lessons(planned)) == 6
    assert {(row.period.start_utc, row.period.end_utc) for row in _lessons(planned)} <= _times(
        candidate, 1
    )
    assert rule_shortfalls(planned, candidate) == ()


def test_the_simultaneous_limit_counts_the_linked_lessons_of_the_other_groups() -> None:
    units = (_unit(1, 10), _unit(2, 11))
    periods = _calendar()
    needs = (_need((10, (1,))), _need((11, (2,)), group_id=2, teacher_id=208, room_id=308))
    snapshot, _ = _school(
        units,
        school_rules=SchoolRuleSet.of((), simultaneous_limits=(_limit(periods, 1, 2, maximum=3),)),
    )

    planned = plan_groups(snapshot, needs, periods)

    assert len(_lessons(planned)) == 12
    assert _overlap_between_groups(planned) == []
    _generate(planned, periods)


@pytest.mark.parametrize("per_day", [1, 2])
def test_the_group_avoids_a_day_on_which_the_class_cannot_keep_the_short_day(per_day) -> None:
    hours = {None: tuple((time(row), time(row + 1)) for row in range(8, 14))}
    periods = _calendar(hours=hours)
    closed = tuple(
        Unavailability(UnavailableResource.CLASS, 10, row)
        for row in periods
        if row.school_date.weekday() == 0 and row.start_local >= ELEVEN
    )
    snapshot, _ = _school(
        (_unit(1, 10),),
        periods=periods,
        unavailable=closed,
        school_rules=SchoolRuleSet.of((), class_hours=ClassHourRules(short_day=ShortDay())),
    )

    planned = plan_groups(snapshot, (_need((10, ()), per_day=per_day),), periods)

    assert len(_lessons(planned)) == 6
    assert 0 not in {row.period.school_date.weekday() for row in _lessons(planned)}


# ------------------------------------------------------------------ random checks


def _random_school(rng):
    buildings = (1, 2) if rng.random() < 0.3 else (None,)
    length = rng.choice((50, 60))
    hours = {
        key: tuple(
            (
                time(first, shift),
                time(first, shift + length) if length < 60 else time(first + 1, shift),
            )
            for first in (8, 9, 10, 11, 12)
        )
        for key, shift in ((None, 0), (1, 0), (2, 0 if rng.random() < 0.5 else 5))
    }
    periods = _calendar(weeks=2, buildings=buildings, hours=hours)
    classes = list(range(10, 10 + rng.randint(2, 4)))
    home = {row: buildings[0] if rng.random() < 0.7 else buildings[-1] for row in classes}
    units, identity = [], 0
    for subject in (101, 102, 103):
        waiting = list(classes)
        while waiting:
            identity += 1
            first = waiting.pop(0)
            partner = next((row for row in waiting if home[row] == home[first]), None)
            members = (first,)
            if partner and rng.random() < 0.3:
                waiting.remove(partner)
                members = (first, partner)
            units.append(
                _unit(
                    identity,
                    first,
                    subject_id=subject,
                    ids=members,
                    teacher=200 + rng.randint(1, 6),
                    room=300 + members[0] - 9,
                    minutes=rng.choice((2, 4, 6)) * length,
                )
            )
    needs = tuple(
        _need(
            *(
                GroupClass(
                    row,
                    linked_units(units, (), row, 101) if rng.random() < 0.6 else (),
                    f"g{group}c{row}",
                )
                for row in sorted(rng.sample(classes, rng.randint(1, len(classes))))
            ),
            group_id=group,
            teacher_id=rng.choice((209, 208, 200 + rng.randint(1, 6))),
            room_id=rng.choice((309, 308)),
            minutes=rng.choice((1, 2, 3, 4)) * length,
            per_day=rng.choice((1, 2)),
        )
        for group in range(1, rng.randint(1, 2) + 1)
    )
    marks = tuple(
        Unavailability(UnavailableResource.TEACHER, teacher, period)
        for teacher in range(201, 210)
        for period in rng.sample(periods, 6)
    )
    changes = {"unavailable": marks}
    linkable = tuple(row.assignment_id for row in units if row.subject_id == 101)
    limit = _limit(periods, *linkable, maximum=rng.randint(2, 4))
    if rng.random() < 0.5:
        changes["school_rules"] = SchoolRuleSet.of((), simultaneous_limits=(limit,))
    if len(buildings) > 1:
        changes |= {
            "class_building_ids": home,
            "room_building": {
                **{300 + row - 9: home[row] for row in classes},
                308: 1,
                309: 2,
            },
            "building_grid": {1: 1, 2: 2},
            "travel_minutes": 30,
        }
    snapshot, _ = _school(tuple(units), periods=periods, **changes)
    return snapshot, periods, needs


def _check(planned, candidate, needs):
    lessons = _lessons(planned)
    _check_pins(planned)
    _check_linked(planned, candidate, needs)
    by_group = {row.group_id: row for row in needs}
    for first, second in combinations(lessons, 2):
        if first.period.overlaps(second.period):
            assert first.teacher_id != second.teacher_id and first.room_id != second.room_id
            assert set(first.class_ids).isdisjoint(second.class_ids)
    for group in lessons:
        linked = {
            unit
            for row in by_group[group.group_id].classes
            if row.class_id in group.class_ids
            for unit in row.unit_ids
        }
        for lesson in candidate.lessons:
            if not lesson.period.overlaps(group.period):
                continue
            unit = planned.assignment_for(lesson.assignment_id)
            assert unit.teacher_id != group.teacher_id and lesson.room_id != group.room_id
            assert lesson.assignment_id in linked or set(unit.class_ids).isdisjoint(group.class_ids)


def _check_pins(planned):
    """One teacher never has two pins of different units at one time, nor a blocked one."""
    rules = planned.school_rules
    if rules is None:
        return
    teacher = {row.assignment_id: row.teacher_id for row in planned.assignments}
    for first, second in combinations(rules.pins, 2):
        if first.periods[0].overlaps(second.periods[0]):
            assert not any(
                teacher[one] == teacher[other] and one != other
                for one in first.assignment_ids
                for other in second.assignment_ids
            )
    for pin in rules.pins:
        # The pins here are named "g<group>c<class>"; the group blocks "Grupo <group>".
        group = f"Grupo {pin.sentence[1:].split('c')[0]}"
        for block in rules.assignment_blocks:
            if block.assignment_id in pin.assignment_ids and block.sentence == group:
                assert not block.period.overlaps(pin.periods[0]), (pin, block)


def _check_linked(planned, candidate, needs):
    """A linked unit with hours left is at the group time, or the shortfall says so."""
    short = {row.sentence for row in rule_shortfalls(planned, candidate)}
    placed = Counter()
    for lesson in candidate.lessons:
        placed[lesson.assignment_id] += lesson.period.duration_minutes
    by_group = {row.group_id: row for row in needs}
    for group in _lessons(planned):
        for row in by_group[group.group_id].classes:
            units = [
                planned.assignment_for(unit)
                for unit in row.unit_ids
                if residual_minutes(planned, unit) > 0
                and planned.assignment_for(unit).teacher_id != group.teacher_id
            ]
            if row.class_id not in group.class_ids or not units:
                continue
            there = any(
                lesson.assignment_id in row.unit_ids
                and lesson.period.start_utc == group.period.start_utc
                for lesson in candidate.lessons
            )
            done = all(
                placed[unit.assignment_id] >= residual_minutes(planned, unit.assignment_id)
                for unit in units
            )
            assert there or done or row.pin_sentence in short, (group, row)


def _random_case(seed):
    rng = random.Random(seed)
    snapshot, periods, needs = _random_school(rng)
    planned = plan_groups(snapshot, needs, periods)
    assert plan_groups(snapshot, needs[::-1], periods).school_rules == planned.school_rules
    candidate = _generate(planned, periods)
    assert _generate(planned, periods) == candidate
    _check(planned, candidate, needs)
    # An update with part of it published, the first week in the past or protected.
    week = iso_week_of(ORIGIN)
    protected = tuple(
        row for row in candidate.lessons if iso_week_of(row.period.school_date) == week
    )
    movable = tuple(row for row in candidate.lessons if row not in protected and rng.random() < 0.6)
    updated = replace(
        snapshot,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        protected_dates=frozenset(ORIGIN + timedelta(days=day) for day in range(7)),
        protected_lessons=protected,
        baseline_lessons=movable,
    )
    replanned = plan_groups(updated, needs, periods, published=_lessons(planned))
    again = _update(replanned, periods)
    _check(
        replanned,
        replace(
            again,
            lessons=tuple(
                row for row in again.lessons if iso_week_of(row.period.school_date) != week
            ),
        ),
        needs,
    )
    assert {row for row in _lessons(replanned) if iso_week_of(row.period.school_date) == week} == {
        row for row in _lessons(planned) if iso_week_of(row.period.school_date) == week
    }
    assert set(protected) <= set(again.lessons)


@pytest.mark.parametrize("seed", range(10))
def test_random_schools(seed) -> None:
    for case in range(12):
        _random_case(seed * 1000 + case)


@pytest.mark.parametrize("seed", range(40))
def test_the_weekly_pattern_is_free_in_as_many_weeks_as_possible(seed) -> None:
    rng = random.Random(seed)
    periods = _calendar()
    marks = tuple(
        Unavailability(UnavailableResource.TEACHER, 209, row)
        for row in periods
        if rng.random() < 0.55
    )
    snapshot, _ = _school((_unit(1, 10),), unavailable=marks)
    lessons = rng.randint(1, 3)

    planned = plan_groups(snapshot, (_need((10, ()), minutes=60 * lessons),), periods)

    free = {
        (row.school_date.weekday(), row.start_local, iso_week_of(row.school_date)[1])
        for row in periods
        if not any(mark.overlaps(row) for mark in marks)
    }
    weeks = sorted({key[2] for key in free})
    times = sorted({key[:2] for key in free})
    best = max(
        (
            sum(all((*one, week) in free for one in combo) for week in weeks)
            for combo in combinations(times, lessons)
            if len({day for day, _start in combo}) == lessons
        ),
        default=0,
    )
    chosen: dict[int, set] = {}
    for row in _lessons(planned):
        day = row.period.school_date
        chosen.setdefault(iso_week_of(day)[1], set()).add((day.weekday(), row.period.start_local))
    used = Counter(frozenset(rows) for rows in chosen.values() if len(rows) == lessons)
    if best:
        assert max(used.values()) == best


@pytest.mark.parametrize(
    ("classes", "lessons", "missing"),
    [((10, 11), 6, {}), ((12,), 6, {}), ((11,), 0, {"Grupo 1": 360})],
    ids=["reaches one class", "reaches none", "no free hour"],
)
def test_a_subject_window_holds_for_an_unlinked_group(classes, lessons, missing) -> None:
    """The window of 10:00 to 11:00 is for the subject in classes 10 and 11."""
    snapshot, periods = _school((_unit(1, 10, subject_id=102),))
    scope = RuleScope(
        timezone_name=periods[0].timezone_name,
        dates=tuple(sorted({row.school_date for row in periods})),
        assignments=(),
        building_on=lambda class_id, day: None,
        has_buildings=False,
    )
    start = time(20) if classes == (11,) else TEN
    window = SchoolRule(
        RuleKind.SUBJECT_WINDOW,
        (RuleTarget(TargetKind.SUBJECT, 101),)
        + tuple(RuleTarget(TargetKind.CLASS, row) for row in (10, 11)),
        3,
        id=1,
        start_time=start,
        end_time=time(start.hour + 1),
    )
    group = LessonScope(1, 209, 101, classes)
    closed = subject_window_hours((window,), scope, (group,))
    need = _need(*((row,) for row in classes), closed=closed.get(1, ()))

    planned = plan_groups(snapshot, (need,), periods)

    assert len(_lessons(planned)) == lessons
    if 12 not in classes:
        assert all(row.period.start_local == TEN for row in _lessons(planned))
    assert dict(planned.school_rules.group_missing) == missing


@pytest.mark.parametrize("first", [1, 2], ids=["the far group first", "the near group first"])
def test_two_groups_that_share_a_joint_linked_lesson_leave_time_to_travel(first) -> None:
    """Class 10 cannot have the joint lesson at 11:00 and the other group at 12:00 far away."""
    units = (_unit(1, 10, ids=(10, 11), teacher=201, room=301, minutes=120),)
    hours = ((ELEVEN, TWELVE), (TWELVE, time(13)))
    periods = _calendar(weeks=1, buildings=(1, 2), hours={1: hours, 2: hours})
    marks = tuple(
        Unavailability.physical(UnavailableResource.TEACHER, teacher, row)
        for teacher, start in ((209, TWELVE), (208, ELEVEN))
        for row in periods
        if (row.school_date, row.start_local) != (ORIGIN, start)
    )
    snapshot, _ = _school(
        units,
        periods=periods,
        unavailable=marks,
        class_building_ids={10: 1, 11: 1},
        room_building={301: 1, 308: 1, 309: 2},
        building_grid={1: 1, 2: 2},
        travel_minutes=30,
    )
    far = _need((10, (1,)), group_id=first, minutes=60)
    near = _need((11, (1,)), group_id=3 - first, teacher_id=208, room_id=308, minutes=60)

    planned = plan_groups(snapshot, (far, near), periods)

    assert len(_lessons(planned)) == 1
    assert sum(minutes for _, minutes in planned.school_rules.group_missing) == 60


def test_a_joint_lesson_shared_with_an_unlinked_class_is_reported_as_not_met() -> None:
    snapshot, periods = _school((_unit(1, 10, ids=(10, 11)),))
    need = _need(GroupClass(10, (1,), "Grupo 1 na turma A"), GroupClass(11))

    planned = plan_groups(snapshot, (need,), periods)

    assert len(_lessons(planned)) == 6
    assert dict(planned.school_rules.group_missing) == {"Grupo 1 na turma A": 360}
