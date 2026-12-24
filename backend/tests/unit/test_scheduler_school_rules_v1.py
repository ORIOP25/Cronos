"""Phase 4 S2: UNAVAILABLE, SWAP_DAY and NO_LESSONS in the engine (F4-R10..R48).

Without a database: ``translate_rules`` turns rules into primitives, which the
eligibility, construction and validation code of the engine then obeys.
"""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace

import pytest

from app.scheduler.composition import generate_schedule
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
    VALIDATOR_VERSION,
    ValidationViolationCode,
    validate_candidate,
)
from app.scheduler.domain.capacity import eligible_periods
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice
from app.scheduler.domain.role_capacity import TeacherRole, iso_week_of
from app.scheduler.domain.school_rules import (
    RuleKind,
    RuleStatus,
    RuleTarget,
    SchoolRule,
    TargetKind,
    TargetRole,
)
from app.scheduler.domain.serialization import (
    candidate_digest,
    payload_digest,
    snapshot_from_dict,
    snapshot_to_dict,
)
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.placement_model import _lunch_cache_salt
from app.scheduler.infrastructure.rule_translation import RuleScope, translate_rules
from app.scheduler.infrastructure.snapshot import _preference_unavailability
from app.scheduler.lab.fixtures import (
    AssignmentSpec,
    FixtureSpec,
    _normalize_periods,
    build_snapshot,
)

TZ = "Europe/Lisbon"
ORIGIN = date(2026, 9, 21)  # Monday
TEACHER = UnavailableResource.TEACHER
CLASS = UnavailableResource.CLASS
NINE, TEN_TEN, HALF_EIGHT, NINE_FORTY = time(9), time(10, 10), time(8, 30), time(9, 40)
B1, B2 = 1, 2


def day(offset):
    return ORIGIN + timedelta(days=offset)


def period(offset, start=NINE, building=None):
    end = time(start.hour + 1, start.minute)
    return normalize_period(day(offset), start, end, TZ, building)


def weekdays(weeks, starts=(NINE,)):
    return tuple(
        period(week * 7 + weekday, start)
        for week in range(weeks)
        for weekday in range(5)
        for start in starts
    )


def assignment(identity=1, *, classes=(1,), teacher=1, subject=10, minutes=60):
    return Assignment(
        identity,
        classes,
        subject,
        teacher,
        frozenset({identity}),
        (ModuleRequirement(identity, 1, minutes),),
    )


def snapshot(periods, assignments, **kwargs):
    return PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=ORIGIN,
        preferred_end_date=ORIGIN + timedelta(days=120),
        hard_end_date=ORIGIN + timedelta(days=150),
        timezone_name=TZ,
        grid_slots=tuple(
            dict.fromkeys(
                GridSlot(row.school_date.weekday(), row.start_local, row.end_local, row.building_id)
                for row in periods
            )
        ),
        assignments=tuple(assignments),
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=kwargs.pop("unavailable", ()),
        **kwargs,
    )


def rule(
    kind=RuleKind.UNAVAILABLE,
    *,
    teachers=(),
    classes=(),
    excepted=(),
    subjects=(),
    buildings=(),
    identity=1,
    **fields,
):
    targets = (
        *(RuleTarget(TargetKind.TEACHER, row) for row in teachers),
        *(RuleTarget(TargetKind.CLASS, row) for row in classes),
        *(RuleTarget(TargetKind.CLASS, row, TargetRole.EXCEPT) for row in excepted),
        *(RuleTarget(TargetKind.SUBJECT, row) for row in subjects),
        *(RuleTarget(TargetKind.BUILDING, row) for row in buildings),
    )
    return SchoolRule(kind, targets, len(targets), id=identity, **fields)


def swap(source, target, *, teachers=(1,), buildings=()):
    return rule(
        RuleKind.SWAP_DAY,
        teachers=teachers,
        buildings=buildings,
        params={"from_date": source.isoformat(), "to_date": target.isoformat()},
    )


def scope(target, periods):
    return RuleScope(
        timezone_name=target.timezone_name,
        dates=tuple(sorted({row.school_date for row in periods})),
        assignments=target.assignments,
        building_on=target.class_building_on,
        has_buildings=bool(target.class_building_ids),
    )


def with_rules(target, periods, *rules):
    effects = translate_rules(rules, scope(target, periods))
    return replace(
        target,
        unavailable=(*target.unavailable, *effects.unavailable),
        school_rules=effects.school_rules,
    )


def eligible(target, periods, identity=1):
    return eligible_periods(target, target.assignment_for(identity), periods)


def lesson_at(slot, identity=1):
    return ScheduledLesson(
        lesson_id=1,
        assignment_id=identity,
        period=slot,
        room_id=identity,
        credit_minutes=60,
        slices=(ModuleSlice(1, identity, 0, 60),),
    )


def codes(target, *lessons):
    report = validate_candidate(target, CandidateSchedule(lessons=lessons))
    return {row.code for row in report.violations}


# ------------------------------------------------------------------ vigency (R10..R12)


def test_f4_r10_ten_unavailable_days_get_no_lessons_and_the_hours_move():
    periods = weekdays(6)
    ten_days = rule(teachers=(1,), starts_on=day(14), ends_on=day(23))
    base = snapshot(periods, [assignment(minutes=18 * 60)])
    target = with_rules(base, periods, ten_days)

    result = generate_schedule(target, periods, time_limit_seconds=10)

    assert result.outcome == "COMPLETE"
    dates = [row.period.school_date for row in result.candidate.lessons]
    assert len(dates) == 18
    assert [value for value in dates if day(14) <= value <= day(23)] == []


def test_f4_r11_the_day_after_the_end_is_eligible_and_used_when_needed():
    periods = weekdays(2)
    until_wednesday = rule(teachers=(1,), starts_on=ORIGIN, ends_on=day(2))
    target = with_rules(snapshot(periods, [assignment(minutes=5 * 60)]), periods, until_wednesday)

    assert [row.school_date for row in eligible(target, periods)] == [
        day(n) for n in (3, 4, 7, 8, 9, 10, 11)
    ]
    candidate = construct_schedule(target, periods)
    assert sorted(row.period.school_date for row in candidate.lessons)[0] == day(3)


def test_f4_r12_two_equal_crossing_rules_have_the_digest_of_their_union():
    periods = weekdays(2)
    base = snapshot(periods, [assignment()], class_building_ids={1: B1})
    for limits in ({}, {"buildings": (B1,)}):
        first = rule(teachers=(1,), starts_on=day(0), ends_on=day(3), identity=1, **limits)
        second = rule(teachers=(1,), starts_on=day(2), ends_on=day(8), identity=2, **limits)
        union = rule(teachers=(1,), starts_on=day(0), ends_on=day(8), identity=3, **limits)
        digests = {
            payload_digest(snapshot_to_dict(with_rules(base, periods, *rules)))
            for rules in ((first, second), (second, first), (union,), (union, union))
        }
        assert len(digests) == 1
        assert digests != {payload_digest(snapshot_to_dict(base))}


def test_f4_r26_a_rule_that_is_off_leaves_the_initial_snapshot():
    periods = weekdays(1)
    base = snapshot(periods, [assignment()])
    off = rule(teachers=(1,), status=RuleStatus.OFF)

    target = with_rules(base, periods, off)

    assert target.school_rules is None
    assert snapshot_to_dict(target) == snapshot_to_dict(base)
    assert "school_rules" not in snapshot_to_dict(base)


# ------------------------------------------------------------------ who the rule reaches


def test_unavailable_limited_to_classes_blocks_only_their_assignments():
    periods = (period(0),)
    rows = [assignment(1, classes=(1,)), assignment(2, classes=(2,)), assignment(3, classes=(1, 2))]
    base = snapshot(periods, rows)

    only = with_rules(base, periods, rule(teachers=(1,), classes=(2,)))
    except_two = with_rules(base, periods, rule(teachers=(1,), excepted=(2,)))

    assert [bool(eligible(only, periods, n)) for n in (1, 2, 3)] == [True, False, False]
    assert [bool(eligible(except_two, periods, n)) for n in (1, 2, 3)] == [False, True, False]
    assert only.unavailable == ()


def test_unavailable_of_a_class_reaches_every_teacher():
    periods = (period(0),)
    base = snapshot(periods, [assignment(1, classes=(1,)), assignment(2, classes=(2,), teacher=2)])

    target = with_rules(base, periods, rule(classes=(2,)))

    assert [(row.resource_type, row.resource_id) for row in target.unavailable] == [(CLASS, 2)]
    assert [bool(eligible(target, periods, n)) for n in (1, 2)] == [True, False]


def test_no_lessons_blocks_the_subject_within_its_limits():
    periods = (period(0), period(1))
    rows = [
        assignment(1, subject=10),
        assignment(2, subject=11, classes=(2,)),
        assignment(3, subject=10, classes=(3,), teacher=3),
    ]
    base = snapshot(periods, rows)

    everywhere = with_rules(
        base, periods, rule(RuleKind.NO_LESSONS, subjects=(10,), starts_on=day(0), ends_on=day(0))
    )
    one_teacher = with_rules(
        base, periods, rule(RuleKind.NO_LESSONS, subjects=(10,), teachers=(3,))
    )

    assert [len(eligible(everywhere, periods, n)) for n in (1, 2, 3)] == [1, 2, 1]
    assert [len(eligible(one_teacher, periods, n)) for n in (1, 2, 3)] == [2, 2, 0]


# ------------------------------------------------------------------ buildings (R29)


def _two_buildings(*, building_grid=None, second_building=B2):
    """Class 1 in building 1, class 2 in building 2, one teacher for both.

    The teacher has a blank mark only in building 1, on Tuesday at 10:10.
    """
    periods = tuple(
        period(offset, start, building)
        for offset in (0, 1)
        for building, start in ((B1, NINE), (B1, TEN_TEN), (B2, HALF_EIGHT), (B2, NINE_FORTY))
    )
    base = snapshot(
        periods,
        [assignment(1, classes=(1,)), assignment(2, classes=(2,))],
        class_building_ids={1: B1, 2: second_building},
        building_grid=building_grid or {},
        unavailable=(Unavailability(TEACHER, 1, period(1, TEN_TEN, B1)),),
    )
    return base, periods


def _monday(target, periods, identity):
    return [
        row.start_local for row in eligible(target, periods, identity) if row.school_date == ORIGIN
    ]


def test_f4_r29_a_rule_without_building_forbids_the_clock_time_in_both():
    base, periods = _two_buildings()
    nine_to_ten = rule(teachers=(1,), start_time=NINE, end_time=time(10))

    target = with_rules(base, periods, nine_to_ten)

    assert _monday(target, periods, 1) == [TEN_TEN]
    assert _monday(target, periods, 2) == []


def test_f4_r29_a_rule_of_one_building_forbids_only_its_hours():
    base, periods = _two_buildings()
    nine_to_ten = rule(teachers=(1,), buildings=(B1,), start_time=NINE, end_time=time(10))

    target = with_rules(base, periods, nine_to_ten)

    assert _monday(target, periods, 1) == [TEN_TEN]
    assert _monday(target, periods, 2) == [HALF_EIGHT, NINE_FORTY]
    assert [row.start_local for row in eligible(target, periods) if row.school_date == day(1)] == []


def test_f4_r29_a_building_without_its_own_grid_still_matches():
    venue = 3
    # Class 2 sits in a venue without its own grid and follows the grid of building 2.
    base, periods = _two_buildings(building_grid={B1: B1, B2: B2, venue: B2}, second_building=venue)

    target = with_rules(base, periods, rule(classes=(2,), buildings=(venue,)))

    assert _monday(target, periods, 2) == []
    assert _monday(target, periods, 1) == [NINE, TEN_TEN]


# ------------------------------------------------------------------ swap day


def _marks(periods, cells, *, swapped_days, alternation_start=None):
    """``cells`` maps (building, weekday, start) to the week numbers with an Aulas mark."""
    signatures = {
        index: (building, weekday, start, time(start.hour + 1, start.minute))
        for index, (building, weekday, start) in enumerate(cells)
    }
    hard, _, _ = _preference_unavailability(
        TEACHER,
        [(1, index, 2, week) for index, key in enumerate(cells) for week in cells[key]],
        SimpleNamespace(periods=periods, signature_by_timeslot=signatures),
        submitted={1: alternation_start},
        swapped_days=swapped_days,
    )
    return tuple(hard)


def _free(periods, hard, rows):
    target = snapshot(periods, rows[0], unavailable=hard)
    return [
        (row.school_date, row.start_local, row.building_id) for row in eligible(target, periods)
    ]


def test_swap_day_moves_the_monday_marks_to_wednesday():
    periods = tuple(
        period(week * 7 + weekday, start)
        for week in (0, 1)
        for weekday in (0, 2)
        for start in (NINE, TEN_TEN)
    )
    base = snapshot(periods, [assignment()])
    effects = translate_rules([swap(day(0), day(2))], scope(base, periods))
    hard = _marks(periods, {(None, 0, NINE): (1,)}, swapped_days=effects.swapped_days)

    free = _free(periods, (*hard, *effects.unavailable), [[assignment()]])

    assert free == [(day(2), NINE, None), (day(7), NINE, None)]


def test_swap_day_takes_the_alternation_week_of_the_source_date():
    periods = (period(0), period(9), period(14), period(16))
    base = snapshot(periods, [assignment()])
    # Monday of week 1 has a mark, Monday of week 2 none: swap day 0 into day 9 (week 2).
    effects = translate_rules([swap(day(0), day(9))], scope(base, periods))
    hard = _marks(
        periods,
        {(None, 0, NINE): (1,)},
        swapped_days=effects.swapped_days,
        alternation_start=ORIGIN,
    )

    free = _free(periods, (*hard, *effects.unavailable), [[assignment()]])

    assert free == [(day(9), NINE, None), (day(14), NINE, None)]


def test_swap_day_of_one_building_keeps_the_marks_of_the_other():
    base, periods = _two_buildings()
    periods = tuple(
        period(offset, start, building)
        for offset in (0, 2)
        for building, start in ((B1, NINE), (B2, HALF_EIGHT))
    )
    effects = translate_rules([swap(day(0), day(2), buildings=(B1,))], scope(base, periods))
    # Marks only on Monday in building 1; only on Wednesday in building 2.
    hard = _marks(
        periods,
        {(B1, 0, NINE): (1,), (B2, 2, HALF_EIGHT): (1,), (B2, 0, HALF_EIGHT): ()},
        swapped_days=effects.swapped_days,
    )
    target = with_rules(
        replace(base, unavailable=hard, grid_slots=snapshot(periods, base.assignments).grid_slots),
        periods,
        swap(day(0), day(2), buildings=(B1,)),
    )

    assert [(row.school_date, row.start_local) for row in eligible(target, periods, 1)] == [
        (day(2), NINE)
    ]
    assert [(row.school_date, row.start_local) for row in eligible(target, periods, 2)] == [
        (day(2), HALF_EIGHT)
    ]


# ------------------------------------------------------------------ validator and contracts


def test_the_validator_refuses_a_lesson_in_forbidden_hours():
    periods = (period(0),)
    base = snapshot(periods, [assignment()])
    lesson = lesson_at(periods[0])
    assert codes(base, lesson) == set()

    for forbidding in (rule(teachers=(1,)), rule(teachers=(1,), classes=(1,))):
        target = with_rules(base, periods, forbidding)
        assert codes(target, lesson) == {ValidationViolationCode.RESOURCE_UNAVAILABLE}
    assert VALIDATOR_VERSION == "v21"


def test_the_blocks_survive_serialization_and_change_the_cache_key():
    periods = (period(0),)
    base = snapshot(periods, [assignment()])
    target = with_rules(base, periods, rule(teachers=(1,), classes=(1,)))

    restored = snapshot_from_dict(snapshot_to_dict(target))

    assert restored.school_rules == target.school_rules
    assert eligible(restored, periods) == ()
    assert _lunch_cache_salt(target, "s") != _lunch_cache_salt(base, "s")
    # Every cached window carries the key: it stays short whatever the number of blocks.
    many = with_rules(base, weekdays(20), rule(teachers=(1,), classes=(1,)))
    assert len(many.school_rules.cache_text()) == 64
    assert many.school_rules.cache_text() != target.school_rules.cache_text()


def test_the_rule_hours_stay_on_the_clock_when_the_clock_changes():
    autumn, spring = date(2026, 10, 25), date(2027, 3, 28)
    target = snapshot((period(0),), [assignment()])

    def hours(timezone_name, value, **fields):
        effects = translate_rules(
            [rule(teachers=(1,), **fields)],
            replace(scope(target, ()), timezone_name=timezone_name, dates=(value,)),
        )
        (row,) = effects.unavailable
        return row.period.start_utc.astimezone(UTC).time(), row.period.end_utc.astimezone(
            UTC
        ).time()

    assert hours(TZ, autumn, start_time=NINE, end_time=time(10)) == (NINE, time(10))
    assert hours(TZ, spring, start_time=NINE, end_time=time(10)) == (time(8), NINE)
    # Azores skips 00:00-00:59 that night: the whole day starts at the first real minute.
    assert hours("Atlantic/Azores", spring) == (time(1), time(23, 59))


# ------------------------------------------------------------------ nothing changes (R42)

# Computed on the base commit (before the school rules reached the engine).
BASE_DIGESTS = (
    (
        "75b3a3704a77e398bc3b0028eb97d6728190738000b4d55e36ec7229fd31344d",
        "b4c2b8c74858fe6395d1447de59d2aff4b00e203018d41bcb1873f96a26bc466",
    ),
    (
        "3cbc7b7a884a687675ccca073bcd5d1a9dc10ee0d10c6e5f2950510db9e341c3",
        "8391dd42b18696017caa5b686d2c64eb259a1c6a8c2bec6792a672c55f59192a",
    ),
)


def test_f4_r42_lab_fixtures_without_rules_keep_their_digests():
    base = dict(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=ORIGIN,
        preferred_end_date=date(2026, 10, 30),
        hard_end_date=date(2026, 11, 30),
        timezone_name=TZ,
        grid_slots=((0, NINE, time(10)), (0, time(10), time(11)), (2, NINE, time(10))),
        periods=tuple(
            (date(2026, 9, d), time(h), time(h + 1))
            for d in (21, 23, 28, 30)
            for h in (9, 10)
            if not (h == 10 and d in (23, 30))
        ),
    )
    specs = (
        FixtureSpec(**base, assignments=(AssignmentSpec(1, 100, (120,), (500, 501)),)),
        FixtureSpec(
            **base,
            assignments=(
                AssignmentSpec(1, 100, (120,), (500,)),
                AssignmentSpec(2, 100, (60, 60), (501,)),
                AssignmentSpec(1, 200, (60,), (502,)),
            ),
            unavailable=(("teacher", 100, (ORIGIN, NINE, time(10))),),
            soft_unavailable=(("class", 1, (day(2), NINE, time(10))),),
        ),
    )
    digests = []
    for spec in specs:
        target, periods = build_snapshot(spec), _normalize_periods(spec)
        candidate = construct_schedule(target, periods)
        digests.append((payload_digest(snapshot_to_dict(target)), candidate_digest(candidate)))

    assert tuple(digests) == BASE_DIGESTS


# ------------------------------------------------------------------ role cap (F4-I07)


@pytest.mark.parametrize("future_protected", [False, True], ids=["free_wednesday", "protected"])
def test_f4_i07_a_rule_starting_mid_week_never_refuses_lessons_already_given(future_protected):
    """The rule shrinks the week below the lessons given: no refusal, and nothing new fits."""
    periods = weekdays(2, starts=(NINE, TEN_TEN))
    facts = [period(0), period(0, TEN_TEN), period(1), period(1, TEN_TEN)]
    if future_protected:
        facts.append(period(2))
    protected = tuple(
        ScheduledLesson(
            lesson_id=number,
            assignment_id=1,
            period=slot,
            room_id=1,
            credit_minutes=60,
            slices=(ModuleSlice(number, 1, (number - 1) * 60, 60),),
        )
        for number, slot in enumerate(facts, start=1)
    )
    base = snapshot(
        periods,
        [assignment(minutes=8 * 60)],
        role_weeks_per_year=40,
        role_margin_percent=0,
        teacher_roles=(TeacherRole(1, 1, 7200),),
        now_utc=datetime(2026, 9, 22, 18, tzinfo=UTC),
        protected_dates=frozenset({day(2)}) if future_protected else frozenset(),
        protected_lessons=protected,
    )
    thursday_on = rule(teachers=(1,), starts_on=day(3), ends_on=day(4))
    target = with_rules(base, periods, thursday_on)
    week = iso_week_of(ORIGIN)
    assert base.weekly_teaching_cap(1, *week) == 420
    assert target.weekly_teaching_cap(1, *week) == 180
    assert sum(row.period.duration_minutes for row in protected) == (
        300 if future_protected else 240
    )

    assert ValidationViolationCode.ROLE_CAPACITY not in codes(target, *protected)
    result = generate_schedule(target, periods, time_limit_seconds=10)

    assert result.outcome == "COMPLETE"
    assert result.report.valid, result.report.violations
    new = [row for row in result.candidate.lessons if row.lesson_id > len(protected)]
    assert len(new) == 8 - len(protected)
    assert [row for row in new if iso_week_of(row.period.school_date) == week] == []
