"""Phase 4 S14a: room rules, computers and room courses.

Risk scenarios F4-R15 to R18 and R42: room resolution, precedence, exceptions,
computers, choice order, buildings and a full small school through construction.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, time, timedelta
from time import monotonic

import pytest

from app.scheduler.application import publishing
from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    GridSlot,
    HomeRoom,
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
from app.scheduler.domain.capacity import eligible_periods, rooms_for
from app.scheduler.domain.diagnostics import (
    DiagnosisCode,
    diagnose_partial,
    unplaced_cause_map,
    unplaced_rule_sentences,
)
from app.scheduler.domain.home_rooms import RoomHabits, room_choice_costs
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice, UnplacedModule
from app.scheduler.domain.rule_primitives import (
    AssignmentBlock,
    RoleMarginDay,
    RoomChoice,
    SchoolRuleSet,
    TeacherWeekLimit,
)
from app.scheduler.domain.school_rules import (
    RuleKind,
    RuleStrength,
    RuleTarget,
    SchoolRule,
    TargetKind,
    TargetRole,
    rule_sentence,
    validate_rule,
)
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.recovery_construction import construct_recovery
from app.scheduler.infrastructure.room_assignment import assign_rooms_by_period
from app.scheduler.infrastructure.rule_translation import LessonScope, RuleScope, translate_rules

TZ = "Europe/Lisbon"
ORIGIN = date(2026, 9, 21)  # Monday
B1, B2 = 1, 2
B1_STARTS = (time(9, 0), time(10, 10))
B2_STARTS = (time(8, 30), time(9, 40))
ROOM_NAMES = {
    100: "Sala A",
    101: "Sala B",
    102: "Sala Pequena",
    103: "Sala C",
    104: "Sala D",
}


def day(offset: int) -> date:
    return ORIGIN + timedelta(days=offset)


def _slot(offset: int, start: time, *, building: int | None = None, end: time | None = None):
    stop = end or time(start.hour + 1, start.minute)
    return normalize_period(day(offset), start, stop, TZ, building_id=building)


def _assignment(
    identity: int,
    *,
    classes: tuple[int, ...] = (10,),
    teacher: int = 1,
    subject: int = 10,
    rooms: frozenset[int] = frozenset({100, 101}),
    minutes: int = 60,
) -> Assignment:
    return Assignment(
        identity,
        classes,
        subject,
        teacher,
        rooms,
        (ModuleRequirement(1, 1, minutes),),
    )


def _snapshot(assignments, periods, *, rules=None, **changes) -> PlanningSnapshot:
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
        ),
        "assignments": tuple(assignments),
        "executed_minutes": {},
        "blocked_dates": frozenset(),
        "unavailable": (),
        "school_rules": rules,
    }
    values.update(changes)
    return PlanningSnapshot(**values)


def _rule(
    kind: RuleKind,
    *,
    rooms=(),
    teachers=(),
    subjects=(),
    classes=(),
    except_classes=(),
    courses=(),
    identity: int = 1,
    **fields,
) -> SchoolRule:
    targets = (
        *(RuleTarget(TargetKind.ROOM, row) for row in rooms),
        *(RuleTarget(TargetKind.TEACHER, row) for row in teachers),
        *(RuleTarget(TargetKind.SUBJECT, row) for row in subjects),
        *(RuleTarget(TargetKind.CLASS, row) for row in classes),
        *(RuleTarget(TargetKind.CLASS, row, TargetRole.EXCEPT) for row in except_classes),
        *(RuleTarget(TargetKind.COURSE, row) for row in courses),
    )
    return SchoolRule(kind, targets, len(targets), id=identity, **fields)


def _scope(snapshot, periods, *, dates=None, names=None, **facts) -> RuleScope:
    values = {
        "room_capacities": {},
        "room_computers": {},
        "room_courses": {},
        "class_courses": {},
        "class_sizes": {},
        "technological_subjects": frozenset(),
        "computer_subjects": frozenset(),
    }
    values.update(facts)
    return RuleScope(
        timezone_name=snapshot.timezone_name,
        dates=tuple(sorted(set(dates or [row.school_date for row in periods]))),
        assignments=snapshot.assignments,
        building_on=snapshot.class_building_on,
        has_buildings=bool(snapshot.class_building_ids),
        names=names
        if names is not None
        else {(TargetKind.ROOM, key): name for key, name in ROOM_NAMES.items()},
        **values,
    )


def _with_rules(snapshot, periods, *rules, dates=None, names=None, **facts):
    effects = translate_rules(rules, _scope(snapshot, periods, dates=dates, names=names, **facts))
    target = replace(
        snapshot,
        unavailable=(*snapshot.unavailable, *effects.unavailable),
        school_rules=effects.school_rules,
    )
    return target, effects


def _choice(rules: SchoolRuleSet | None, assignment_id: int, when: date) -> RoomChoice | None:
    return None if rules is None else rules.rooms_on(assignment_id, when)


# ------------------------------------------------------------------ reserved (R15)


def test_f4_r15_a_reserved_room_is_never_used_by_teachers_outside_the_audience():
    periods = tuple(_slot(offset, start) for offset in range(5) for start in B1_STARTS)
    a = _assignment(1, classes=(10,), teacher=1)
    b = _assignment(2, classes=(11,), teacher=2)
    reserved = _rule(RuleKind.ROOM_RESERVED, rooms=(100,), teachers=(1,))
    snapshot = _snapshot((a, b), periods)
    target, _ = _with_rules(snapshot, periods, reserved)
    monday = _slot(0, time(9))

    assert rooms_for(target, a, monday) == frozenset({100, 101})
    assert rooms_for(target, b, monday) == frozenset({101})


def test_two_reserved_rules_for_one_room_unite_their_audiences():
    periods = (_slot(0, time(9)),)
    a = _assignment(1, classes=(10,), teacher=1)
    b = _assignment(2, classes=(11,), teacher=2)
    c = _assignment(3, classes=(12,), teacher=3)
    first = _rule(RuleKind.ROOM_RESERVED, rooms=(100,), teachers=(1,), identity=1)
    second = _rule(RuleKind.ROOM_RESERVED, rooms=(100,), teachers=(2,), identity=2)
    snapshot = _snapshot((a, b, c), periods)
    target, _ = _with_rules(snapshot, periods, first, second)

    assert rooms_for(target, a, periods[0]) == frozenset({100, 101})
    assert rooms_for(target, b, periods[0]) == frozenset({100, 101})
    assert rooms_for(target, c, periods[0]) == frozenset({101})


def test_f4_r15_room_assignment_and_validation_respect_the_reservation():
    periods = (_slot(0, time(9)), _slot(0, time(10)))
    b = _assignment(2, classes=(11,), teacher=2)
    reserved = _rule(RuleKind.ROOM_RESERVED, rooms=(100,), teachers=(1,))
    snapshot = _snapshot((b,), periods)
    target, _ = _with_rules(snapshot, periods, reserved)
    when = periods[0]
    lesson = ScheduledLesson(
        1,
        b.assignment_id,
        when,
        100,
        60,
        (ModuleSlice(1, 1, 0, 60),),
    )
    candidate = CandidateSchedule((lesson,))
    assert ValidationViolationCode.INELIGIBLE_ROOM in {
        row.code for row in validate_candidate(target, candidate).violations
    }

    passed = assign_rooms_by_period(target, candidate)
    assert passed.lessons[0].room_id == 101
    assert validate_candidate(target, passed).valid


def test_a_protected_lesson_in_a_forbidden_room_is_not_revalidated():
    periods = (_slot(0, time(9)),)
    assignment = _assignment(1)
    forbidden = _rule(RuleKind.ROOM_FORBIDDEN, rooms=(100,), teachers=(1,))
    snapshot = _snapshot((assignment,), periods)
    target, _ = _with_rules(snapshot, periods, forbidden)
    lesson = ScheduledLesson(1, 1, periods[0], 100, 60, (ModuleSlice(1, 1, 0, 60),))
    protected = replace(target, protected_lessons=(lesson,))
    candidate = CandidateSchedule((lesson,))

    assert ValidationViolationCode.INELIGIBLE_ROOM not in {
        row.code for row in validate_candidate(protected, candidate).violations
    }


# ------------------------------------------------------------------ required (R16)


def test_f4_r16_a_required_room_restricts_only_its_audience_and_is_one_daily_choice():
    periods = tuple(_slot(offset, start) for offset in range(5) for start in B1_STARTS)
    a = _assignment(1, classes=(10,), teacher=1)
    b = _assignment(2, classes=(11,), teacher=2)
    required = _rule(RuleKind.ROOM_REQUIRED, rooms=(100,), teachers=(1,))
    snapshot = _snapshot((a, b), periods)
    target, _ = _with_rules(snapshot, periods, required)
    monday = _slot(0, time(9))

    assert rooms_for(target, a, monday) == frozenset({100})
    assert rooms_for(target, b, monday) == frozenset({100, 101})
    choices = [
        row for row in target.school_rules.room_choices if row.assignment_id == a.assignment_id
    ]
    assert len(choices) == 1
    assert choices[0].days == ()
    assert choices[0].allowed == frozenset({100})


# ------------------------------------------------------------------ exception (R17)


def test_f4_r17_an_excepted_class_uses_the_other_rooms():
    periods = (_slot(0, time(9)),)
    a = _assignment(1, classes=(10,), teacher=1)
    excepted = _assignment(2, classes=(11,), teacher=1)
    required = _rule(
        RuleKind.ROOM_REQUIRED,
        rooms=(100,),
        teachers=(1,),
        except_classes=(11,),
    )
    snapshot = _snapshot((a, excepted), periods)
    target, _ = _with_rules(snapshot, periods, required)

    assert rooms_for(target, a, periods[0]) == frozenset({100})
    assert rooms_for(target, excepted, periods[0]) == frozenset({100, 101})


# ------------------------------------------------------------------ joint room too small (R18)


def test_f4_r18_a_joint_required_room_too_small_leaves_no_room_and_names_it():
    periods = (_slot(0, time(9)), _slot(1, time(9)))
    joint = _assignment(1, classes=(10, 11), teacher=1, rooms=frozenset({100, 101}))
    required = _rule(RuleKind.ROOM_REQUIRED, rooms=(102,), teachers=(1,))
    snapshot = _snapshot((joint,), periods)
    names = {(TargetKind.ROOM, 102): "Sala Pequena", (TargetKind.TEACHER, 1): "1"}
    target, _ = _with_rules(
        snapshot,
        periods,
        required,
        names=names,
        room_capacities={100: 50, 101: 50, 102: 20},
        class_sizes={10: 25, 11: 25},
    )

    assert rooms_for(target, joint, periods[0]) == frozenset()
    assert eligible_periods(target, joint, periods) == ()
    (choice,) = target.school_rules.room_choices
    assert choice.allowed == frozenset()
    assert choice.too_small == ("Sala Pequena",)
    assert choice.sentence == rule_sentence(required, names)
    assert construct_schedule(target, periods, allow_partial=True) is None


# ------------------------------------------------------------------ precedence


def test_required_room_precedence_is_class_then_teacher_then_subject_then_course():
    periods = (_slot(0, time(9)),)
    assignment = _assignment(1, rooms=frozenset({100, 101, 102, 103, 104}))
    course_rule = _rule(RuleKind.ROOM_REQUIRED, rooms=(104,), courses=(1,), identity=4)
    subject_rule = _rule(RuleKind.ROOM_REQUIRED, rooms=(103,), subjects=(10,), identity=3)
    teacher_rule = _rule(RuleKind.ROOM_REQUIRED, rooms=(102,), teachers=(1,), identity=2)
    class_rule = _rule(RuleKind.ROOM_REQUIRED, rooms=(101,), classes=(10,), identity=1)
    snapshot = _snapshot((assignment,), periods)
    target, _ = _with_rules(
        snapshot,
        periods,
        course_rule,
        subject_rule,
        teacher_rule,
        class_rule,
        class_courses={10: 1},
    )

    assert rooms_for(target, assignment, periods[0]) == frozenset({101})
    target, _ = _with_rules(
        snapshot, periods, course_rule, subject_rule, teacher_rule, class_courses={10: 1}
    )
    assert rooms_for(target, assignment, periods[0]) == frozenset({102})
    target, _ = _with_rules(snapshot, periods, course_rule, subject_rule, class_courses={10: 1})
    assert rooms_for(target, assignment, periods[0]) == frozenset({103})
    target, _ = _with_rules(snapshot, periods, course_rule, class_courses={10: 1})
    assert rooms_for(target, assignment, periods[0]) == frozenset({104})


def test_a_rule_that_only_excepts_a_class_stays_at_its_teacher_level():
    periods = (_slot(0, time(9)),)
    assignment = _assignment(1, classes=(10,), teacher=1, rooms=frozenset({100, 101, 102}))
    class_rule = _rule(RuleKind.ROOM_REQUIRED, rooms=(100,), classes=(10,), identity=1)
    teacher_rule = _rule(
        RuleKind.ROOM_REQUIRED,
        rooms=(101,),
        teachers=(1,),
        except_classes=(11,),
        identity=2,
    )
    subject_rule = _rule(RuleKind.ROOM_REQUIRED, rooms=(102,), subjects=(10,), identity=3)
    snapshot = _snapshot((assignment,), periods)
    target, _ = _with_rules(snapshot, periods, class_rule, teacher_rule, subject_rule)

    assert rooms_for(target, assignment, periods[0]) == frozenset({100})
    target, _ = _with_rules(snapshot, periods, teacher_rule, subject_rule)
    assert rooms_for(target, assignment, periods[0]) == frozenset({101})


def test_two_required_rules_of_the_winning_level_union_their_rooms():
    periods = (_slot(0, time(9)),)
    assignment = _assignment(1, rooms=frozenset({100, 101, 102, 103}))
    first = _rule(RuleKind.ROOM_REQUIRED, rooms=(100,), teachers=(1,), identity=1)
    second = _rule(RuleKind.ROOM_REQUIRED, rooms=(101,), teachers=(1,), identity=2)
    snapshot = _snapshot((assignment,), periods)
    target, _ = _with_rules(snapshot, periods, first, second)

    assert rooms_for(target, assignment, periods[0]) == frozenset({100, 101})


# ------------------------------------------------------------------ exception dates and computers


def test_room_exception_on_two_dates_drops_the_required_room_only_there():
    periods = tuple(_slot(offset, time(9)) for offset in range(5))
    assignment = _assignment(1)
    required = _rule(RuleKind.ROOM_REQUIRED, rooms=(100,), teachers=(1,), identity=1)
    exception = _rule(
        RuleKind.ROOM_EXCEPTION,
        teachers=(1,),
        params={"other_rooms": True},
        dates=(day(1), day(2)),
        identity=2,
    )
    snapshot = _snapshot((assignment,), periods)
    target, _ = _with_rules(snapshot, periods, required, exception)

    for offset in (0, 3, 4):
        assert rooms_for(target, assignment, _slot(offset, time(9))) == frozenset({100})
    for offset in (1, 2):
        assert rooms_for(target, assignment, _slot(offset, time(9))) == frozenset({100, 101})
        choice = _choice(target.school_rules, 1, day(offset))
        assert choice.preferred == (100,)
        assert choice.relaxed == (100,)
    assert any(row.days == () for row in target.school_rules.room_choices)


def test_a_subject_that_requires_computers_keeps_computer_rooms_and_the_exception_waives_it():
    periods = (_slot(0, time(9)), _slot(1, time(9)))
    assignment = _assignment(1, rooms=frozenset({100, 101, 102}))
    snapshot = _snapshot((assignment,), periods)
    facts = {"computer_subjects": frozenset({10}), "room_computers": {100: 0, 101: 12, 102: 0}}
    target, _ = _with_rules(snapshot, periods, **facts)

    assert rooms_for(target, assignment, periods[0]) == frozenset({101})

    exception = _rule(
        RuleKind.ROOM_EXCEPTION,
        teachers=(1,),
        params={"without_computers": True},
        dates=(day(0),),
        identity=2,
    )
    target, _ = _with_rules(snapshot, periods, exception, **facts)
    assert rooms_for(target, assignment, periods[0]) == frozenset({100, 101, 102})
    assert rooms_for(target, assignment, periods[1]) == frozenset({101})


def test_an_unmarked_technological_rule_does_not_reach_and_a_marked_one_does():
    periods = (_slot(0, time(9)),)
    plain = _assignment(1, subject=10)
    tech = _assignment(2, classes=(11,), subject=11)
    rule = _rule(
        RuleKind.ROOM_REQUIRED,
        rooms=(100,),
        classes=(10, 11),
        params={"technological_only": True},
        identity=1,
    )
    snapshot = _snapshot((plain, tech), periods)
    target, _ = _with_rules(snapshot, periods, rule, technological_subjects=frozenset({11}))

    assert rooms_for(target, plain, periods[0]) == frozenset({100, 101})
    assert rooms_for(target, tech, periods[0]) == frozenset({100})


# ------------------------------------------------------------------ choice order


def test_room_choice_order_has_the_five_ranks():
    assignment = _assignment(1, rooms=frozenset({100, 101, 102, 103, 104}))
    homes = {10: 101}
    choice = RoomChoice(
        assignment.assignment_id,
        (),
        None,
        (100, 102),
        relaxed=(100,),
        course_rooms=(103,),
    )
    habits = RoomHabits()
    costs = {
        room: room_choice_costs(
            homes,
            habits,
            assignment,
            ORIGIN,
            room,
            foreign_claims=0,
            published_change=0,
            eligible_room_ids=assignment.eligible_room_ids,
            room_choice=choice,
        )
        for room in (100, 101, 102, 103, 104)
    }

    assert sorted(costs, key=costs.__getitem__) == [100, 101, 102, 103, 104]
    assert costs[100][0] < costs[101][0] < costs[102][0] < costs[103][0] < costs[104][0]


def test_without_room_information_the_costs_are_exactly_todays():
    assignment = _assignment(1, rooms=frozenset({100, 101}))
    habits = RoomHabits()

    assert room_choice_costs(
        {10: 100},
        habits,
        assignment,
        ORIGIN,
        100,
        foreign_claims=0,
        published_change=0,
        eligible_room_ids=assignment.eligible_room_ids,
    ) == (0, 0, 0, 0, 0)
    assert room_choice_costs(
        {10: 100},
        habits,
        assignment,
        ORIGIN,
        101,
        foreign_claims=2,
        published_change=1,
        eligible_room_ids=assignment.eligible_room_ids,
    ) == (1, 0, 2, 0, 1)


def test_a_hypothetical_lesson_scope_declares_no_room_eligibility_explicitly():
    assert LessonScope(1, 1, 10, (10,)).eligible_room_ids is None
    required = _rule(RuleKind.ROOM_REQUIRED, rooms=(100,), teachers=(1,))
    scope = RuleScope(
        timezone_name=TZ,
        dates=(ORIGIN,),
        assignments=(LessonScope(1, 1, 10, (10,)),),
        building_on=lambda class_id, day: None,
        has_buildings=False,
    )

    effects = translate_rules((required,), scope)

    assert effects.school_rules is None


def test_room_courses_rank_after_preferred_and_before_any_other():
    periods = (_slot(0, time(9)),)
    assignment = _assignment(1, rooms=frozenset({100, 101, 102, 103}))
    preferred = _rule(
        RuleKind.ROOM_PREFERRED,
        rooms=(102, 100),
        teachers=(1,),
        strength=RuleStrength.PREFERENCE,
        params={"room_order": [102, 100]},
    )
    snapshot = _snapshot((assignment,), periods)
    target, _ = _with_rules(
        snapshot,
        periods,
        preferred,
        class_courses={10: 1},
        room_courses={101: frozenset({1}), 103: frozenset({2})},
    )

    choice = _choice(target.school_rules, 1, day(0))
    assert choice.allowed is None
    assert choice.preferred == (102, 100)
    assert choice.course_rooms == (101,)
    assert rooms_for(target, assignment, periods[0]) == frozenset({100, 101, 102, 103})


def test_course_rooms_share_one_rank_and_keep_the_room_through_the_day():
    periods = tuple(_slot(0, start) for start in (time(9), time(10), time(11)))
    assignment = _assignment(1, rooms=frozenset({100, 101, 102}))
    snapshot = _snapshot((assignment,), periods)
    target, _ = _with_rules(
        snapshot,
        periods,
        class_courses={10: 1},
        room_courses={
            100: frozenset({1}),
            101: frozenset({1}),
            102: frozenset({1}),
        },
    )
    choice = _choice(target.school_rules, 1, day(0))
    assert choice.preferred == ()
    assert choice.course_rooms == (100, 101, 102)
    candidate = CandidateSchedule(
        tuple(
            ScheduledLesson(
                index,
                assignment.assignment_id,
                period,
                102,
                60,
                (ModuleSlice(index, 1, 0, 60),),
            )
            for index, period in enumerate(periods, start=1)
        )
    )

    result = assign_rooms_by_period(target, candidate)

    assert [row.room_id for row in result.lessons] == [102, 102, 102]


def test_room_choice_ranks_keep_courses_together_and_preferred_wins():
    periods = (_slot(0, time(9)),)
    joint = _assignment(1, classes=(10, 11), rooms=frozenset({100, 101, 102, 103, 104}))
    preferred = _rule(
        RuleKind.ROOM_PREFERRED,
        rooms=(102, 103),
        teachers=(1,),
        strength=RuleStrength.PREFERENCE,
        params={"room_order": [102, 103]},
    )
    snapshot = _snapshot((joint,), periods)
    target, _ = _with_rules(
        snapshot,
        periods,
        preferred,
        class_courses={10: 1, 11: 2},
        room_courses={
            100: frozenset({1}),
            101: frozenset({2}),
            102: frozenset({1, 2}),
            104: frozenset({3}),
        },
    )
    choice = _choice(target.school_rules, 1, day(0))
    assert choice.preferred == (102, 103)
    assert {100, 101} <= set(choice.course_rooms)
    costs = {
        room: room_choice_costs(
            {},
            RoomHabits(),
            joint,
            ORIGIN,
            room,
            foreign_claims=0,
            published_change=0,
            eligible_room_ids=joint.eligible_room_ids,
            room_choice=choice,
        )[0]
        for room in (100, 101, 102, 103, 104)
    }

    assert costs[102] < costs[103] < costs[100] == costs[101] < costs[104]


# ------------------------------------------------------------------ buildings


def test_a_required_room_in_another_building_gives_no_room_that_day():
    periods = tuple(
        _slot(0, start, building=building)
        for building, rows in ((B1, B1_STARTS), (B2, B2_STARTS))
        for start in rows
    )
    class_in_b2 = _assignment(1, classes=(11,), teacher=3, rooms=frozenset({100, 101}))
    class_in_b1 = _assignment(2, classes=(10,), teacher=3, rooms=frozenset({100, 101}))
    required = _rule(RuleKind.ROOM_REQUIRED, rooms=(100,), teachers=(3,))
    marks = tuple(
        Unavailability(UnavailableResource.TEACHER, 3, row)
        for row in periods
        if row.building_id == B2
    )
    snapshot = _snapshot(
        (class_in_b2, class_in_b1),
        periods,
        unavailable=marks,
        class_building_ids={10: B1, 11: B2},
        room_building={100: B1, 101: B2},
        building_grid={B1: B1, B2: B2},
    )
    target, _ = _with_rules(snapshot, periods, required)
    b2_period = _slot(0, time(8, 30), building=B2)
    b1_period = _slot(0, time(9, 0), building=B1)

    assert rooms_for(target, class_in_b2, b2_period) == frozenset()
    assert rooms_for(target, class_in_b1, b1_period) == frozenset({100})


# ------------------------------------------------------------------ sentences and validation


def test_room_rule_sentences_and_validation_are_complete():
    names = {
        (TargetKind.ROOM, 100): "Sala A",
        (TargetKind.ROOM, 101): "Sala B",
        (TargetKind.TEACHER, 1): "Ana",
        (TargetKind.CLASS, 10): "A",
        (TargetKind.SUBJECT, 10): "Matemática",
    }
    required = _rule(RuleKind.ROOM_REQUIRED, rooms=(100,), teachers=(1,), dates=(ORIGIN,))
    reserved = _rule(RuleKind.ROOM_RESERVED, rooms=(100,), teachers=(1,), dates=(ORIGIN,))
    forbidden = _rule(RuleKind.ROOM_FORBIDDEN, rooms=(100,), dates=(ORIGIN,))
    preferred = _rule(
        RuleKind.ROOM_PREFERRED,
        rooms=(100, 101),
        teachers=(1,),
        strength=RuleStrength.PREFERENCE,
        params={"room_order": [101, 100]},
        dates=(ORIGIN,),
    )
    exception = _rule(
        RuleKind.ROOM_EXCEPTION,
        teachers=(1,),
        params={"other_rooms": True, "without_computers": True},
        dates=(ORIGIN,),
    )
    for rule in (required, reserved, forbidden, preferred):
        validate_rule(rule)
        sentence = rule_sentence(rule, names)
        assert sentence
        assert "Sala" in sentence
    validate_rule(exception)
    assert rule_sentence(exception, names) == (
        "Exceção de sala com Ana: as salas obrigatórias passam a preferidas, "
        "não são precisos computadores no dia 21/09/2026"
    )
    assert rule_sentence(preferred, names).index("Sala B") < rule_sentence(preferred, names).index(
        "Sala A"
    )

    with pytest.raises(ValueError) as error:
        validate_rule(
            _rule(
                RuleKind.ROOM_PREFERRED,
                rooms=(100,),
                teachers=(1,),
                strength=RuleStrength.PREFERENCE,
                params={"room_order": [101]},
            )
        )
    assert error.value.code == "PARAM_INVALID"
    with pytest.raises(ValueError) as error:
        validate_rule(_rule(RuleKind.ROOM_REQUIRED, rooms=(100,), except_classes=(10,)))
    assert error.value.code == "TARGET_REQUIRED"


# ------------------------------------------------------------------ serialization and R42


def test_f4_r42_no_room_choices_keeps_the_legacy_digest_and_dict():
    assert SchoolRuleSet.of((), None, (), (), None, (), (), ()) is None
    assert VALIDATOR_VERSION == "v21"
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

    assert rules.cache_text() == (
        "68975a6ebc38a8f06e0694874d6429c82e2bd399cf1ccc7e241f0e4dcd61dd53"
    )
    assert "room_choices" not in rules.to_dict()


def test_room_choices_survive_serialization_are_sorted_and_collapse_duplicates():
    first = RoomChoice(
        1,
        (day(1), day(0)),
        frozenset({101, 100}),
        (101, 100),
        relaxed=(101,),
        rule_id=2,
        sentence="b",
        too_small=("Sala Pequena",),
    )
    duplicate = RoomChoice(
        1,
        (day(0), day(1)),
        frozenset({100, 101}),
        (101, 100),
        relaxed=(101,),
        rule_id=9,
        sentence="other",
    )
    second = RoomChoice(
        2,
        (),
        None,
        (100,),
        course_rooms=(101, 102),
        rule_id=1,
        sentence="a",
    )
    rules = SchoolRuleSet(room_choices=(first, duplicate, second))

    assert rules.room_choices == (
        RoomChoice(
            1,
            (day(0), day(1)),
            frozenset({100, 101}),
            (101, 100),
            relaxed=(101,),
        ),
        RoomChoice(2, (), None, (100,), course_rooms=(101, 102)),
    )
    data = rules.to_dict()
    restored = SchoolRuleSet.from_dict(data)
    assert restored == rules
    assert len(data["room_choices"]) == 2
    assert rules.rooms_on(1, day(0)).allowed == frozenset({100, 101})
    assert rules.rooms_on(2, day(99)).preferred == (100,)
    assert rules.rooms_on(3, day(0)) is None
    assert rules.cache_text() != SchoolRuleSet().cache_text()


# ------------------------------------------------------------------ full small school


def test_full_small_school_through_construction_honours_room_rules():
    periods = tuple(_slot(offset, start) for offset in range(2) for start in B1_STARTS)
    first = _assignment(1, classes=(10,), teacher=1, rooms=frozenset({100, 101}))
    second = _assignment(2, classes=(11,), teacher=2, rooms=frozenset({100, 101}))
    missing = _assignment(3, classes=(12,), teacher=3, rooms=frozenset({100, 101}))
    required = _rule(RuleKind.ROOM_REQUIRED, rooms=(100,), teachers=(1,), identity=1)
    forbidden = _rule(RuleKind.ROOM_FORBIDDEN, rooms=(100,), teachers=(2,), identity=2)
    impossible = _rule(RuleKind.ROOM_REQUIRED, rooms=(102,), teachers=(3,), identity=3)
    snapshot = _snapshot((first, second, missing), periods)
    target, _ = _with_rules(snapshot, periods, required, forbidden, impossible)

    candidate = construct_schedule(target, periods, allow_partial=True)

    assert candidate is not None
    assert validate_candidate(target, candidate).valid
    for lesson in candidate.lessons:
        assignment = target.assignment_for(lesson.assignment_id)
        assert lesson.room_id in rooms_for(target, assignment, lesson.period)
    rooms = {row.assignment_id: {row.room_id} for row in candidate.lessons}
    assert rooms.get(1) == {100}
    assert rooms.get(2) == {101}
    assert 3 not in rooms
    assert {row.assignment_id for row in candidate.unplaced} == {3}


# ------------------------------------------------------------------ causes (S14b)


def _partial_metrics(target, candidate, periods):
    return publishing._partial_metrics(target, candidate, periods, None)


def test_f4_r18_joint_required_room_too_small_end_to_end_gives_room_too_small_with_detail():
    periods = tuple(_slot(offset, start) for offset in range(2) for start in B1_STARTS)
    joint = _assignment(1, classes=(10, 11), teacher=1, rooms=frozenset({100, 101}))
    other = _assignment(2, classes=(12,), teacher=2, subject=11)
    required = _rule(RuleKind.ROOM_REQUIRED, rooms=(102,), teachers=(1,))
    names = {(TargetKind.ROOM, 102): "Sala Pequena", (TargetKind.TEACHER, 1): "Professor A"}
    snapshot = _snapshot((joint, other), periods)
    target, _ = _with_rules(
        snapshot,
        periods,
        required,
        names=names,
        room_capacities={100: 50, 101: 50, 102: 20},
        class_sizes={10: 25, 11: 25, 12: 20},
    )

    candidate = construct_schedule(target, periods, allow_partial=True)

    assert candidate is not None
    assert {row.assignment_id for row in candidate.unplaced} == {joint.assignment_id}
    assert unplaced_cause_map(target, candidate, periods)[(1, 1)] is DiagnosisCode.ROOM_TOO_SMALL
    rows = _partial_metrics(target, candidate, periods)["unplaced"]
    row = next(item for item in rows if item["assignment_id"] == joint.assignment_id)
    assert row["cause_code"] == "ROOM_TOO_SMALL"
    assert row["cause_detail"] == "Sala Pequena: 20 lugares para 50 alunos"
    assert [item.code for item in diagnose_partial(target, candidate, periods)] == [
        DiagnosisCode.ROOM_TOO_SMALL
    ]


def test_a_reserved_room_as_the_only_suitable_room_for_another_teacher_is_room_rule():
    periods = (_slot(0, time(9)), _slot(1, time(9)))
    other = _assignment(2, classes=(11,), teacher=2, subject=11, rooms=frozenset({100}))
    reserved = _rule(RuleKind.ROOM_RESERVED, rooms=(100,), teachers=(1,))
    names = {(TargetKind.ROOM, 100): "Sala A", (TargetKind.TEACHER, 1): "Professor A"}
    snapshot = _snapshot((other,), periods)
    target, _ = _with_rules(snapshot, periods, reserved, names=names)
    candidate = CandidateSchedule((), unplaced=(UnplacedModule(2, 1, 60),))

    assert unplaced_cause_map(target, candidate, periods)[(2, 1)] is DiagnosisCode.ROOM_RULE
    row = _partial_metrics(target, candidate, periods)["unplaced"][0]
    assert row["cause_code"] == "ROOM_RULE"
    assert row["cause_detail"] == rule_sentence(reserved, names)
    assert [item.code for item in diagnose_partial(target, candidate, periods)] == [
        DiagnosisCode.ROOM_RULE
    ]


def test_busy_rooms_without_rules_keep_the_generic_cause():
    periods = (_slot(0, time(9)), _slot(1, time(9)))
    assignment = _assignment(1, rooms=frozenset({100}))
    unavailable = tuple(
        Unavailability.physical(UnavailableResource.ROOM, 100, period) for period in periods
    )
    snapshot = _snapshot((assignment,), periods, unavailable=unavailable)
    candidate = CandidateSchedule((), unplaced=(UnplacedModule(1, 1, 60),))

    causes = unplaced_cause_map(snapshot, candidate, periods)

    assert causes[(1, 1)] is DiagnosisCode.INSUFFICIENT_CLASS_TIME


def test_a_room_merely_occupied_by_a_protected_lesson_is_not_a_room_rule():
    periods = (_slot(0, time(9)), _slot(1, time(9)))
    first = _assignment(1, classes=(10,), teacher=1, rooms=frozenset({100}))
    second = _assignment(2, classes=(11,), teacher=2, rooms=frozenset({100}), minutes=120)
    forbidden = _rule(RuleKind.ROOM_FORBIDDEN, rooms=(100,), teachers=(1,))
    snapshot = _snapshot((first, second), periods)
    target, _ = _with_rules(snapshot, periods, forbidden)
    fixed = tuple(
        ScheduledLesson(
            index,
            second.assignment_id,
            period,
            100,
            60,
            (ModuleSlice(index, 1, (index - 9) * 60, 60),),
        )
        for index, period in enumerate(periods, start=9)
    )
    occupied = replace(target, protected_lessons=fixed)
    candidate = CandidateSchedule((), unplaced=(UnplacedModule(1, 1, 60),))

    causes = unplaced_cause_map(occupied, candidate, periods)

    assert causes[(1, 1)] not in (DiagnosisCode.ROOM_RULE, DiagnosisCode.ROOM_TOO_SMALL)


def test_computers_missing_leaves_the_hours_with_room_rule():
    periods = (_slot(0, time(9)), _slot(1, time(9)))
    assignment = _assignment(1, rooms=frozenset({100, 101}))
    snapshot = _snapshot((assignment,), periods)
    target, _ = _with_rules(
        snapshot,
        periods,
        computer_subjects=frozenset({10}),
        room_computers={100: 0, 101: 0},
    )
    candidate = CandidateSchedule((), unplaced=(UnplacedModule(1, 1, 60),))

    assert unplaced_cause_map(target, candidate, periods)[(1, 1)] is DiagnosisCode.ROOM_RULE


def test_a_published_editable_lesson_with_no_allowed_room_leaves_the_recovery_and_others_keep_rooms():
    periods = (_slot(0, time(9)), _slot(0, time(10)))
    gone = _assignment(1, classes=(10,), teacher=1, rooms=frozenset({100}))
    kept = _assignment(2, classes=(11,), teacher=2, subject=11, rooms=frozenset({100, 101}))
    forbidden = _rule(RuleKind.ROOM_FORBIDDEN, rooms=(100,), teachers=(1,))
    names = {(TargetKind.ROOM, 100): "Sala A", (TargetKind.TEACHER, 1): "Professor A"}
    snapshot = _snapshot((gone, kept), periods, home_rooms=(HomeRoom(11, 101),))
    target, _ = _with_rules(snapshot, periods, forbidden, names=names)
    published = (
        ScheduledLesson(1, 1, periods[0], 100, 60, (ModuleSlice(1, 1, 0, 60),)),
        ScheduledLesson(2, 2, periods[0], 101, 60, (ModuleSlice(2, 1, 0, 60),)),
    )
    target = replace(target, baseline_lessons=published)

    candidate = construct_recovery(target, periods, deadline=monotonic() + 20, allow_partial=True)

    assert candidate is not None
    assert validate_candidate(target, candidate).valid
    assert [(row.assignment_id, row.room_id) for row in candidate.lessons] == [(2, 101)]
    assert candidate.unplaced == (UnplacedModule(1, 1, 60),)
    assert unplaced_cause_map(target, candidate, periods)[(1, 1)] is DiagnosisCode.ROOM_RULE
    row = _partial_metrics(target, candidate, periods)["unplaced"][0]
    assert row["cause_code"] == "ROOM_RULE"
    assert row["cause_detail"] == rule_sentence(forbidden, names)


def test_required_small_and_fitting_room_occupied_is_room_rule_not_too_small():
    periods = (_slot(0, time(9)),)
    first = _assignment(1, classes=(10,), teacher=1, rooms=frozenset({101, 102}))
    second = _assignment(2, classes=(11,), teacher=2, subject=11, rooms=frozenset({101}))
    required = _rule(RuleKind.ROOM_REQUIRED, rooms=(100, 101), teachers=(1,))
    names = {
        (TargetKind.ROOM, 100): "Sala Pequena",
        (TargetKind.ROOM, 101): "Sala B",
        (TargetKind.TEACHER, 1): "Professor A",
    }
    snapshot = _snapshot((first, second), periods)
    target, _ = _with_rules(
        snapshot,
        periods,
        required,
        names=names,
        room_capacities={100: 10, 101: 50, 102: 50},
        class_sizes={10: 20, 11: 20},
    )
    occupied = ScheduledLesson(9, 2, periods[0], 101, 60, (ModuleSlice(9, 1, 0, 60),))
    candidate = CandidateSchedule((occupied,), unplaced=(UnplacedModule(1, 1, 60),))

    assert unplaced_cause_map(target, candidate, periods)[(1, 1)] is DiagnosisCode.ROOM_RULE
    row = _partial_metrics(target, candidate, periods)["unplaced"][0]
    assert row["cause_code"] == "ROOM_RULE"
    assert row["cause_detail"] == rule_sentence(required, names)


def test_partial_keeps_a_real_class_shortage_alongside_a_room_rule():
    periods = (_slot(0, time(9)),)
    assignment = _assignment(1, rooms=frozenset({100, 101}), minutes=120)
    forbidden = _rule(RuleKind.ROOM_FORBIDDEN, rooms=(100, 101), teachers=(1,))
    snapshot = _snapshot((assignment,), periods)
    target, _ = _with_rules(snapshot, periods, forbidden)
    candidate = CandidateSchedule((), unplaced=(UnplacedModule(1, 1, 120),))

    diagnoses = diagnose_partial(target, candidate, periods)

    codes = [row.code for row in diagnoses]
    assert DiagnosisCode.ROOM_RULE in codes
    assert DiagnosisCode.INSUFFICIENT_CLASS_TIME in codes


def test_a_protected_lesson_keeps_a_room_forbidden_by_a_new_rule_and_stays_valid():
    periods = (_slot(0, time(9)),)
    assignment = _assignment(1, rooms=frozenset({100, 101}))
    forbidden = _rule(RuleKind.ROOM_FORBIDDEN, rooms=(100,), teachers=(1,))
    snapshot = _snapshot((assignment,), periods)
    target, _ = _with_rules(snapshot, periods, forbidden)
    lesson = ScheduledLesson(1, 1, periods[0], 100, 60, (ModuleSlice(1, 1, 0, 60),))
    protected = replace(target, protected_lessons=(lesson,))
    candidate = CandidateSchedule((lesson,))

    passed = assign_rooms_by_period(protected, candidate)

    assert passed.lessons == (lesson,)
    assert validate_candidate(protected, passed).valid
    assert ValidationViolationCode.INELIGIBLE_ROOM not in {
        row.code for row in validate_candidate(protected, candidate).violations
    }


# ------------------------------------------------------------------ rule blocks (S13/S14)


def _sentence_names(**extra):
    return {
        **{(TargetKind.ROOM, key): name for key, name in ROOM_NAMES.items()},
        (TargetKind.SUBJECT, 10): "Matemática",
        (TargetKind.SUBJECT, 11): "Física",
        (TargetKind.CLASS, 10): "Turma A",
        (TargetKind.CLASS, 11): "Turma B",
        (TargetKind.TEACHER, 1): "Professor A",
        **extra,
    }


def test_an_assignment_block_sentence_does_not_change_equality_or_the_digest():
    periods = (_slot(0, time(9)),)
    snapshot = _snapshot((_assignment(1),), periods)
    plain = SchoolRuleSet(assignment_blocks=(AssignmentBlock(7, periods[0]),))
    spoken = SchoolRuleSet(
        assignment_blocks=(AssignmentBlock(7, periods[0], sentence="Sem aulas."),)
    )

    assert plain == spoken
    assert plain.cache_text() == spoken.cache_text()
    assert "sentence" not in str(spoken.to_dict())

    rule = _rule(RuleKind.NO_LESSONS, subjects=(10,))
    with_names, _ = _with_rules(snapshot, periods, rule, names=_sentence_names())
    without_names, _ = _with_rules(snapshot, periods, rule)
    assert with_names.school_rules.assignment_blocks[0].sentence
    assert without_names.school_rules.assignment_blocks[0].sentence == ""
    assert with_names.school_rules == without_names.school_rules
    assert with_names.school_rules.cache_text() == without_names.school_rules.cache_text()


def test_a_window_that_leaves_too_few_hours_names_its_rule_everywhere():
    periods = (_slot(0, time(9)), _slot(0, time(10)))
    assignment = _assignment(1, classes=(10,), teacher=1, subject=10, minutes=120)
    window = _rule(
        RuleKind.SUBJECT_WINDOW,
        subjects=(10,),
        identity=1,
        start_time=time(9),
        end_time=time(10),
        dates=(day(0),),
    )
    names = _sentence_names()
    target, _ = _with_rules(_snapshot((assignment,), periods), periods, window, names=names)
    candidate = construct_schedule(target, periods, allow_partial=True)

    assert candidate is not None
    assert candidate.unplaced == (UnplacedModule(1, 1, 60),)
    sentence = rule_sentence(window, names)
    assert unplaced_rule_sentences(target, candidate, periods) == {(1, 1): sentence}
    assert unplaced_cause_map(target, candidate, periods) == {(1, 1): DiagnosisCode.SCHOOL_RULE}
    row = _partial_metrics(target, candidate, periods)["unplaced"][0]
    assert row["cause_code"] == "SCHOOL_RULE"
    assert row["cause_detail"] == sentence
    assert [(item.code, item.message) for item in diagnose_partial(target, candidate, periods)] == [
        (DiagnosisCode.SCHOOL_RULE, sentence)
    ]


def test_no_lessons_without_a_module_names_the_rule():
    periods = (_slot(0, time(9)), _slot(0, time(10)))
    assignment = _assignment(1, classes=(10,), teacher=1, subject=10, minutes=120)
    rule = _rule(RuleKind.NO_LESSONS, subjects=(10,), dates=(day(0),), identity=1)
    names = _sentence_names()
    target, _ = _with_rules(_snapshot((assignment,), periods), periods, rule, names=names)
    candidate = CandidateSchedule((), unplaced=(UnplacedModule(1, 1, 120),))

    sentence = rule_sentence(rule, names)
    assert unplaced_rule_sentences(target, candidate, periods) == {(1, 1): sentence}
    assert unplaced_cause_map(target, candidate, periods) == {(1, 1): DiagnosisCode.SCHOOL_RULE}
    assert [(item.code, item.message) for item in diagnose_partial(target, candidate, periods)] == [
        (DiagnosisCode.SCHOOL_RULE, sentence)
    ]


def test_a_real_teacher_shortage_keeps_its_cause_over_a_block_rule():
    periods = (_slot(0, time(9)), _slot(0, time(10)), _slot(0, time(11)))
    first = _assignment(1, classes=(10,), teacher=1, subject=10, minutes=120)
    second = _assignment(2, classes=(11,), teacher=1, subject=11, minutes=120)
    rule = _rule(RuleKind.NO_LESSONS, subjects=(10,), dates=(day(0),), identity=1)
    names = _sentence_names()
    target, _ = _with_rules(_snapshot((first, second), periods), periods, rule, names=names)
    candidate = construct_schedule(target, periods, allow_partial=True)

    assert candidate is not None
    assert [(row.assignment_id, row.minutes) for row in candidate.unplaced] == [(1, 120)]
    assert unplaced_rule_sentences(target, candidate, periods) == {
        (1, 1): rule_sentence(rule, names)
    }
    assert (
        unplaced_cause_map(target, candidate, periods)[(1, 1)]
        is DiagnosisCode.INSUFFICIENT_TEACHER_TIME
    )


def test_a_joint_lesson_blocked_for_one_class_names_the_rule_not_joint_isolation():
    first, second = _slot(0, time(9)), _slot(0, time(10))
    periods = (first, second)
    joint = _assignment(
        1, classes=(10, 11), teacher=1, subject=10, rooms=frozenset({100}), minutes=60
    )
    rule = _rule(
        RuleKind.UNAVAILABLE,
        classes=(11,),
        teachers=(1,),
        identity=1,
        dates=(day(0),),
        start_time=time(10),
        end_time=time(11),
    )
    names = _sentence_names()
    snapshot = _snapshot(
        (joint,),
        periods,
        unavailable=(Unavailability(UnavailableResource.CLASS, 10, first),),
    )
    target, _ = _with_rules(snapshot, periods, rule, names=names)
    candidate = CandidateSchedule((), unplaced=(UnplacedModule(1, 1, 60),))

    sentence = rule_sentence(rule, names)
    assert unplaced_rule_sentences(target, candidate, periods) == {(1, 1): sentence}
    assert unplaced_cause_map(target, candidate, periods) == {(1, 1): DiagnosisCode.SCHOOL_RULE}
    assert [(item.code, item.message) for item in diagnose_partial(target, candidate, periods)] == [
        (DiagnosisCode.SCHOOL_RULE, sentence)
    ]


def test_a_class_unavailable_rule_in_two_buildings_names_its_rule():
    periods = tuple(
        _slot(offset, start, building=building)
        for offset in range(2)
        for building, starts in ((B1, B1_STARTS), (B2, B2_STARTS))
        for start in starts
    )
    first = _assignment(
        1, classes=(10,), teacher=1, subject=10, rooms=frozenset({100}), minutes=120
    )
    second = _assignment(
        2, classes=(11,), teacher=1, subject=11, rooms=frozenset({101}), minutes=60
    )
    rule = _rule(
        RuleKind.UNAVAILABLE,
        classes=(10,),
        teachers=(1,),
        identity=1,
        dates=(day(0),),
        start_time=time(8),
        end_time=time(11, 30),
    )
    names = _sentence_names()
    marks = tuple(
        Unavailability(UnavailableResource.TEACHER, 1, period)
        for period in periods
        if period.school_date == day(1) and period.building_id == B1
    )
    snapshot = _snapshot(
        (first, second),
        periods,
        unavailable=marks,
        class_building_ids={10: B1, 11: B2},
        room_building={100: B1, 101: B2},
        building_grid={B1: B1, B2: B2},
    )
    target, _ = _with_rules(snapshot, periods, rule, names=names)
    candidate = construct_schedule(target, periods, allow_partial=True)

    assert candidate is not None
    assert [(row.assignment_id, row.module_id, row.minutes) for row in candidate.unplaced] == [
        (1, 1, 120)
    ]
    sentence = rule_sentence(rule, names)
    assert unplaced_rule_sentences(target, candidate, periods) == {(1, 1): sentence}
    assert unplaced_cause_map(target, candidate, periods) == {(1, 1): DiagnosisCode.SCHOOL_RULE}


def test_a_block_that_leaves_a_free_hour_keeps_the_existing_cause():
    periods = (_slot(0, time(9)), _slot(0, time(10)))
    assignment = _assignment(1, classes=(10,), teacher=1, subject=10, minutes=120)
    rules = SchoolRuleSet(assignment_blocks=(AssignmentBlock(1, periods[1]),))
    snapshot = _snapshot((assignment,), periods, rules=rules)
    candidate = CandidateSchedule((), unplaced=(UnplacedModule(1, 1, 120),))

    assert unplaced_rule_sentences(snapshot, candidate, periods) == {}
    assert unplaced_cause_map(snapshot, candidate, periods) == {
        (1, 1): DiagnosisCode.INSUFFICIENT_CLASS_TIME
    }
