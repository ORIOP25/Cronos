"""Pure substitute rules (Phase 5 S1): no database, only facts."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest

from app.scheduler.domain.block_shape import AssignmentShape, BlockException, BlockRules
from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import LunchRule
from app.scheduler.domain.projection import FutureLesson, ModuleRequirement
from app.scheduler.domain.role_capacity import TeacherMeeting
from app.scheduler.domain.rule_primitives import (
    ClassHourRules,
    ModuleHold,
    RoomChoice,
    SchoolRuleSet,
    SimultaneousLimit,
)
from app.scheduler.domain.school_rules import RuleKind, RuleTarget, SchoolRule, TargetKind
from app.scheduler.domain.substitution import (
    AssignmentFact,
    CandidateFact,
    GroupLessonFact,
    LessonFact,
    RoomFact,
    SubjectFact,
    SubstituteRoomRequest,
    SubstituteWeekFacts,
    TeacherFact,
    WeekGridBlock,
    availability_exclusions,
    block_limit_exclusions,
    candidate_justification,
    candidate_name_key,
    exclusion,
    is_activity,
    joint_residual_minutes,
    lesson_module_ids,
    next_residual_is_joint,
    ordered_candidates,
    pick_substitute_room,
    role_margin,
    role_meeting_exclusions,
    school_rule_exclusions,
    subject_rule_exclusions,
    substitute_room_request,
    teacher_limit_exclusions,
    teacher_week_meetings,
    travel_exclusions,
)
from app.scheduler.infrastructure.occurrences import _role_rule_effects, _teacher_limit_school_rules
from app.scheduler.infrastructure.rule_translation import LessonScope, RuleScope, translate_rules

TZ = "Europe/Lisbon"
MONDAY = date(2026, 9, 21)  # Monday of ISO week 39
TUESDAY = MONDAY + timedelta(days=1)
WEEK = tuple(MONDAY + timedelta(days=offset) for offset in range(5))
HARD = date(2026, 10, 9)
TEACHER = 201


def _week(**changes) -> SubstituteWeekFacts:
    values = {
        "monday": MONDAY,
        "sunday": MONDAY + timedelta(days=6),
        "iso_year": MONDAY.isocalendar().year,
        "iso_week": MONDAY.isocalendar().week,
        "timezone_name": TZ,
        "week_start": MONDAY,
        "week_end": HARD,
        "weeks_per_year": 1,
        "margin_percent": 0,
        "lunch_minimum": None,
        "grid_by_day": {},
        "blocked_dates": frozenset(),
        "meetings": (),
        "role_rows_by_teacher": {},
        "slot_templates_by_teacher": {},
        "availability_by_teacher": {},
        "lunch_preferences_by_teacher": {},
        "published_intervals_by_teacher": {},
        "block_intervals_by_teacher": {},
        "school_rules": (),
        "has_buildings": False,
        "class_building_ids": {},
        "class_building_days": (),
        "timeslot_keys": {},
        "timeslot_by_key": {},
    }
    values.update(changes)
    return SubstituteWeekFacts(**values)


def _lesson(
    day: date, start: time = time(9), end: time = time(10), *, room_id: int = 301
) -> LessonFact:
    period = normalize_period(day, start, end, TZ)
    return LessonFact(day, period.start_utc, period.end_utc, start, end, room_id)


def test_an_activity_is_a_lesson_outside_the_building_of_its_class() -> None:
    lesson = _lesson(MONDAY, room_id=303)
    week = _week(
        has_buildings=True,
        class_building_ids={10: 1},
        rooms=(RoomFact(303, 9, 30, 0, 3, False),),
        planned_room_type_id=1,
    )

    assert is_activity(lesson, (10,), week) is True


def test_a_lesson_in_the_building_of_its_class_is_no_activity() -> None:
    lesson = _lesson(MONDAY, room_id=301)
    week = _week(
        has_buildings=True,
        class_building_ids={10: 1},
        rooms=(RoomFact(301, 9, 30, 0, 1, False),),
        planned_room_type_id=1,
    )

    assert is_activity(lesson, (10,), week) is False


@pytest.mark.parametrize(
    ("participant_mode", "listed", "expected"),
    [
        pytest.param("ALL", frozenset(), 1, id="all"),
        pytest.param("LISTED", frozenset({201}), 1, id="listed"),
        pytest.param("LISTED", frozenset({999}), 0, id="listed-other"),
        pytest.param("ALL_EXCEPT", frozenset({999}), 1, id="all-except"),
        pytest.param("ALL_EXCEPT", frozenset({201}), 0, id="all-except-self"),
    ],
)
def test_teacher_week_meetings_follow_the_participant_mode(
    participant_mode, listed, expected
) -> None:
    week = _week(meetings=((MONDAY, time(9), time(10), 7, participant_mode, listed),))

    meetings = teacher_week_meetings(week, 201)

    if expected:
        assert meetings == (
            TeacherMeeting(
                teacher_id=201,
                school_date=MONDAY,
                start_local=time(9),
                end_local=time(10),
                role_type_id=7,
            ),
        )
    else:
        assert meetings == ()


def _rooms_week(**changes) -> SubstituteWeekFacts:
    values = {
        "has_buildings": True,
        "class_building_ids": {10: 1},
        "class_sizes": {10: 20},
        "class_home_rooms": {10: 301},
        "rooms": (
            RoomFact(301, 1, 30, 0, 1, False),
            RoomFact(302, 2, 30, 1, 1, False),
        ),
    }
    values.update(changes)
    return _week(**values)


def test_substitute_room_keeps_the_room_that_fits() -> None:
    week = _rooms_week()
    lesson = _lesson(MONDAY, room_id=301)
    subject = SubjectFact(101, 1, False, True)

    request = substitute_room_request(week, 7, 3, lesson, subject, (10,), member_log_ids=())

    assert isinstance(request, SubstituteRoomRequest)
    assert pick_substitute_room(week, request, None) == (301, "")


def test_substitute_room_picks_another_eligible_room() -> None:
    week = _rooms_week()
    lesson = _lesson(MONDAY, room_id=301)
    subject = SubjectFact(101, 2, False, True)

    request = substitute_room_request(week, 7, 3, lesson, subject, (10,), member_log_ids=())

    assert isinstance(request, SubstituteRoomRequest)
    assert pick_substitute_room(week, request, None) == (302, "")


def test_substitute_room_is_none_when_no_eligible_room_is_free() -> None:
    week = _rooms_week(occupied_rooms=frozenset({302}))
    lesson = _lesson(MONDAY, room_id=301)
    subject = SubjectFact(101, 2, False, True)
    request = substitute_room_request(week, 7, 3, lesson, subject, (10,), member_log_ids=())
    assert isinstance(request, SubstituteRoomRequest)
    choice = RoomChoice(0, allowed=frozenset({302}), sentence="Sem sala compatível.")

    assert pick_substitute_room(week, request, choice) == (None, "Sem sala compatível.")


def _rule(kind, params=None, *, teacher_id=TEACHER, **when) -> SchoolRule:
    return SchoolRule(
        kind=kind,
        targets=(RuleTarget(TargetKind.TEACHER, teacher_id),),
        target_count=1,
        params=params or {},
        **when,
    )


def _school_effects(week: SubstituteWeekFacts, lesson: LessonFact):
    return translate_rules(
        week.school_rules,
        RuleScope(
            timezone_name=week.timezone_name,
            dates=(lesson.school_date,),
            assignments=(LessonScope(0, TEACHER, 101, (10,)),),
            building_on=lambda class_id, day: None,
            has_buildings=week.has_buildings,
        ),
    )


def _role_margin_school_rules(week: SubstituteWeekFacts, teacher_id: int) -> SchoolRuleSet | None:
    rules = [rule for rule in week.school_rules if rule.kind is RuleKind.ROLE_MARGIN]
    return translate_rules(
        rules,
        RuleScope(
            timezone_name=week.timezone_name,
            dates=tuple(week.monday + timedelta(days=offset) for offset in range(5)),
            assignments=(LessonScope(0, teacher_id, None, ()),),
            building_on=lambda class_id, day: None,
            has_buildings=week.has_buildings,
        ),
    ).school_rules


def test_f5_r15_a_protected_role_slot_excludes_the_hour() -> None:
    week = _week(slot_templates_by_teacher={TEACHER: ((1, MONDAY.weekday(), time(9), time(10)),)})
    teacher = TeacherFact(TEACHER, False, None)
    excluded = role_meeting_exclusions(
        week,
        teacher,
        _lesson(MONDAY, time(9), time(10)),
        swapped_days={},
        unavailable=(),
        school_rules=None,
    )
    later = role_meeting_exclusions(
        week,
        teacher,
        _lesson(MONDAY, time(10), time(11)),
        swapped_days={},
        unavailable=(),
        school_rules=None,
    )

    assert [(row["code"], row["message"]) for row in excluded] == [
        ("role", "O professor tem um cargo protegido neste horário.")
    ]
    assert later == []


def test_f5_r16_a_rule_with_dates_excludes_only_its_date() -> None:
    holiday = TUESDAY
    after = holiday + timedelta(days=1)
    week = _week(
        school_rules=(
            _rule(RuleKind.UNAVAILABLE, dates=(holiday,), start_time=time(9), end_time=time(10)),
        )
    )
    results = []
    for day in (holiday, after):
        lesson = _lesson(day, time(9), time(10))
        effects = _school_effects(week, lesson)
        exclusions = school_rule_exclusions(
            week, lesson, school_rules=effects.school_rules, unavailable=effects.unavailable
        )
        results.append([(row["code"], row["message"]) for row in exclusions])

    assert results == [
        [("school_rule", "Uma regra da escola não permite esta substituição neste horário.")],
        [],
    ]


@pytest.mark.parametrize(
    ("taught", "expected"),
    [
        pytest.param(
            120,
            [
                (
                    "school_rule",
                    "Uma regra da escola limita as horas ou os dias de aulas deste professor.",
                )
            ],
            id="at-maximum",
        ),
        pytest.param(60, [], id="one-lesson-below"),
    ],
)
def test_f5_r17_a_teacher_at_the_weekly_maximum_is_excluded(taught, expected) -> None:
    week = _week(
        school_rules=(_rule(RuleKind.TEACHER_HOURS, {"max_minutes": 120}),),
        grid_by_day={
            day: (WeekGridBlock(day.weekday() + 1, None, day.weekday(), 540, 600),) for day in WEEK
        },
        teaching_by_teacher={TEACHER: (((10,), MONDAY, taught, time(9)),)},
    )
    lesson = _lesson(TUESDAY, time(9), time(10))

    exclusions = teacher_limit_exclusions(
        week,
        TeacherFact(TEACHER, False, None),
        lesson,
        (10,),
        school_rules=_teacher_limit_school_rules(week, lesson),
    )

    assert [(row["code"], row["message"]) for row in exclusions] == expected


def test_role_margin_uses_the_rule_margin_or_the_school_default() -> None:
    default = _week(margin_percent=50)
    ruled = _week(
        margin_percent=50,
        school_rules=(_rule(RuleKind.ROLE_MARGIN, {"margin_percent": 100}),),
    )

    assert role_margin(default, TEACHER, school_rules=None) == 50
    assert (
        role_margin(ruled, TEACHER, school_rules=_role_margin_school_rules(ruled, TEACHER)) == 100
    )


def test_only_a_teacher_with_roles_has_the_rules_of_the_week_translated() -> None:
    """A rule at 01:30 does not exist on the Sunday the clock changes, and nobody needs it."""
    rule = _rule(RuleKind.UNAVAILABLE, start_time=time(1, 30), end_time=time(1, 45))
    week = _week(monday=date(2026, 3, 23), sunday=date(2026, 3, 29), school_rules=(rule,))

    assert _role_rule_effects(week, TEACHER) == (None, ((), None, {}, ()))


def test_marked_cell_uses_the_swapped_day_and_its_timeslot() -> None:
    week = _week(
        timeslot_keys={1: (None, time(9), time(10))},
        timeslot_by_key={(None, TUESDAY.weekday(), time(9), time(10)): 2},
    )

    marked = week.marked_cell({(201, MONDAY, None): TUESDAY}, 201, MONDAY, 1, 1)

    assert marked == (TUESDAY, 2)


def _availability_week(**changes) -> SubstituteWeekFacts:
    return _week(
        grid_by_day={MONDAY: (WeekGridBlock(1, None, MONDAY.weekday(), 540, 600),)},
        **changes,
    )


def test_a_submitted_teacher_is_excluded_on_a_blank_availability_cell() -> None:
    week = _availability_week(availability_by_teacher={TEACHER: {}})

    excluded = availability_exclusions(
        week,
        TeacherFact(TEACHER, True, None),
        _lesson(MONDAY),
        timeslot_id=1,
        swapped_days={},
    )

    assert [(row["code"], row["message"]) for row in excluded] == [
        ("unavailable", "O professor deixou este bloco em branco na sua disponibilidade.")
    ]


@pytest.mark.parametrize("score", [0, 2, 3])
def test_an_availability_mark_keeps_the_teacher_eligible(score) -> None:
    week = _availability_week(availability_by_teacher={TEACHER: {(1, 1): score}})

    assert (
        availability_exclusions(
            week,
            TeacherFact(TEACHER, True, None),
            _lesson(MONDAY),
            timeslot_id=1,
            swapped_days={},
        )
        == []
    )


def test_a_teacher_without_a_submitted_availability_is_free() -> None:
    week = _availability_week(availability_by_teacher={})

    assert (
        availability_exclusions(
            week,
            TeacherFact(TEACHER, False, None),
            _lesson(MONDAY),
            timeslot_id=1,
            swapped_days={},
        )
        == []
    )


def test_travel_excludes_a_short_switch_between_buildings() -> None:
    earlier = normalize_period(MONDAY, time(9), time(10), TZ)

    excluded = travel_exclusions(
        _lesson(MONDAY, time(10), time(11)),
        TeacherFact(TEACHER, False, None),
        timezone_name=TZ,
        travel_minutes=30,
        lunch_rule=None,
        lunch_start=None,
        published_placements=[(earlier, 1)],
        group_placements=(),
        block_placements=(),
        proposed_building_id=2,
    )

    assert [(row["code"], row["message"]) for row in excluded] == [
        ("travel", "O candidato não tem tempo para viajar entre edifícios.")
    ]


def test_travel_reports_an_overlapping_active_block_as_operational_conflict() -> None:
    block = normalize_period(MONDAY, time(10), time(11), TZ)

    excluded = travel_exclusions(
        _lesson(MONDAY, time(10), time(11)),
        TeacherFact(TEACHER, False, None),
        timezone_name=TZ,
        travel_minutes=30,
        lunch_rule=None,
        lunch_start=None,
        published_placements=(),
        group_placements=(),
        block_placements=[(block, 1)],
        proposed_building_id=1,
    )

    assert [(row["code"], row["message"]) for row in excluded] == [
        ("operational_conflict", "Candidato em conflito com uma substituição já planeada.")
    ]


def test_next_residual_is_joint_checks_the_first_module_still_missing() -> None:
    modules = (
        ModuleRequirement(101, 1, 60),
        ModuleRequirement(102, 2, 60),
    )

    assert next_residual_is_joint(modules, {101: 60}, frozenset({102})) is True
    assert next_residual_is_joint(modules, {101: 60}, frozenset({101})) is False
    assert next_residual_is_joint(modules, {101: 60, 102: 60}, frozenset({102})) is False


def test_joint_residual_minutes_uses_the_best_progress_of_each_module() -> None:
    modules = {1: (ModuleRequirement(101, 1, 100),), 2: (ModuleRequirement(101, 1, 100),)}

    residual = joint_residual_minutes(
        (1, 2), modules, {1: {101: 40}, 2: {101: 60}}, frozenset({101})
    )

    assert residual == 40
    assert joint_residual_minutes((), modules, {}, frozenset({101})) == 0


def test_lesson_module_ids_projects_the_credit_of_the_substitute_lesson() -> None:
    modules = (ModuleRequirement(101, 1, 100),)
    lesson = FutureLesson(7, MONDAY, 540, 60, 60)

    assert lesson_module_ids(modules, {}, lesson, ()) == (101,)


@pytest.mark.parametrize(
    ("earlier", "expected"), [(0, (101,)), (1, (101, 102)), (2, (102,)), (5, (102,))]
)
def test_a_substitute_lesson_after_the_whole_plan_gives_the_end_of_it(earlier, expected) -> None:
    """The published lessons already fill the plan until the next generation."""
    modules = (ModuleRequirement(101, 1, 90), ModuleRequirement(102, 2, 90))
    before = [FutureLesson(row + 1, MONDAY, 480 + row, 60, 60) for row in range(earlier)]

    assert lesson_module_ids(modules, {}, FutureLesson(9, MONDAY, 540, 60, 60), before) == expected


def test_subject_rules_exclude_a_held_module_day() -> None:
    lesson = _lesson(MONDAY, time(9), time(10))
    week = _week()
    translated = SchoolRuleSet(
        module_holds=(ModuleHold(assignment_id=1, module_id=101, days=(MONDAY,)),)
    )
    lesson_future = FutureLesson(7, MONDAY, 540, 60, 60)

    excluded = subject_rule_exclusions(
        translated,
        week,
        lesson,
        stable_key="replaced",
        subject_id=10,
        assignments=(AssignmentFact(1, 10),),
        modules_by_assignment={1: (ModuleRequirement(101, 1, 100),)},
        completed_by_assignment={1: {}},
        earlier_lessons={},
        lesson_future=lesson_future,
    )

    assert [(row["code"], row["message"]) for row in excluded] == [
        ("school_rule", "Uma regra da escola não permite dar este módulo neste dia.")
    ]


def test_subject_rules_exclude_a_simultaneous_limit_with_another_lesson() -> None:
    lesson = _lesson(MONDAY, time(9), time(10))
    week = _week(
        subject_intervals_by_day={(10, MONDAY): (("replaced", 540, 600), ("other", 540, 600))}
    )
    translated = SchoolRuleSet(simultaneous_limits=(SimultaneousLimit((1, 2), (MONDAY,), 1),))
    lesson_future = FutureLesson(7, MONDAY, 540, 60, 60)

    excluded = subject_rule_exclusions(
        translated,
        week,
        lesson,
        stable_key="replaced",
        subject_id=10,
        assignments=(AssignmentFact(1, 10),),
        modules_by_assignment={1: (ModuleRequirement(101, 1, 100),)},
        completed_by_assignment={1: {}},
        earlier_lessons={},
        lesson_future=lesson_future,
    )

    assert [row["code"] for row in excluded] == ["school_rule"]


def test_the_teachers_own_lunch_excludes_an_overlapping_lesson() -> None:
    week = _availability_week(
        availability_by_teacher={TEACHER: {(1, 1): 2}},
        lunch_minimum=60,
        lunch_preferences_by_teacher={TEACHER: {(MONDAY.weekday(), 1): time(9, 0)}},
    )
    teacher = TeacherFact(TEACHER, True, None)

    excluded = availability_exclusions(
        week, teacher, _lesson(MONDAY, time(9), time(10)), timeslot_id=1, swapped_days={}
    )

    assert [(row["code"], row["message"]) for row in excluded] == [
        ("teacher_lunch", "A aula sobrepõe-se ao almoço escolhido pelo professor.")
    ]


def test_a_lunch_preference_without_a_school_lunch_rule_excludes_nothing() -> None:
    week = _availability_week(
        availability_by_teacher={TEACHER: {(1, 1): 2}},
        lunch_minimum=None,
        lunch_preferences_by_teacher={TEACHER: {(MONDAY.weekday(), 1): time(9, 0)}},
    )
    teacher = TeacherFact(TEACHER, True, None)

    excluded = availability_exclusions(
        week, teacher, _lesson(MONDAY, time(9), time(10)), timeslot_id=1, swapped_days={}
    )

    assert excluded == []


def test_a_lunch_two_hours_after_the_lesson_excludes_nothing() -> None:
    week = _availability_week(
        availability_by_teacher={TEACHER: {(1, 1): 2}},
        lunch_minimum=60,
        lunch_preferences_by_teacher={TEACHER: {(MONDAY.weekday(), 1): time(11, 0)}},
    )
    teacher = TeacherFact(TEACHER, True, None)

    excluded = availability_exclusions(
        week, teacher, _lesson(MONDAY, time(9), time(10)), timeslot_id=1, swapped_days={}
    )

    assert excluded == []


_THREE_SLOTS = (
    WeekGridBlock(1, None, 0, 540, 600),
    WeekGridBlock(2, None, 0, 600, 660),
    WeekGridBlock(3, None, 0, 660, 720),
)
_FIVE_SLOTS = (
    *_THREE_SLOTS,
    WeekGridBlock(4, None, 0, 720, 780),
    WeekGridBlock(5, None, 0, 780, 840),
)
_BLOCK_LIMIT = exclusion(
    "block_limit",
    "A disciplina do substituto passaria o limite de tempos seguidos ou por dia desta turma.",
    "assignment",
)


def _block_week(**changes) -> SubstituteWeekFacts:
    return _week(grid_by_day={MONDAY: _THREE_SLOTS}, **changes)


def test_f5_r40_three_lessons_in_a_row_with_block_max_two_exclude_the_substitute() -> None:
    week = _block_week(
        block_rules=BlockRules((AssignmentShape(1, block_max=2),)),
        published_intervals_by_assignment={
            (
                1,
                MONDAY,
            ): ((540, 600), (600, 660))
        },
    )

    excluded = block_limit_exclusions(
        week,
        _lesson(MONDAY, time(11), time(12)),
        (AssignmentFact(1, 10),),
        member_log_ids=(),
    )

    assert excluded == [_BLOCK_LIMIT]


def test_f5_r40_more_lessons_than_day_max_exclude_the_substitute() -> None:
    week = _week(
        grid_by_day={MONDAY: _FIVE_SLOTS},
        block_rules=BlockRules((AssignmentShape(1, block_max=2, day_max=2),)),
        published_intervals_by_assignment={
            (
                1,
                MONDAY,
            ): ((540, 600), (660, 720))
        },
    )

    excluded = block_limit_exclusions(
        week,
        _lesson(MONDAY, time(13), time(14)),
        (AssignmentFact(1, 10),),
        member_log_ids=(),
    )

    assert excluded == [_BLOCK_LIMIT]


def test_f5_r40_facts_already_above_the_limit_alone_never_exclude() -> None:
    week = _week(
        grid_by_day={MONDAY: _FIVE_SLOTS},
        block_rules=BlockRules((AssignmentShape(1, block_max=2),)),
        published_intervals_by_assignment={
            (
                1,
                MONDAY,
            ): ((540, 600), (600, 660), (660, 720))
        },
    )

    excluded = block_limit_exclusions(
        week,
        _lesson(MONDAY, time(13), time(14)),
        (AssignmentFact(1, 10),),
        member_log_ids=(),
    )

    assert excluded == []


def test_f5_r40_no_block_limits_never_exclude() -> None:
    lesson = _lesson(MONDAY, time(11), time(12))
    assignment = (AssignmentFact(1, 10),)

    assert block_limit_exclusions(_week(), lesson, assignment, member_log_ids=()) == []
    week = _block_week(
        block_rules=BlockRules((AssignmentShape(1, concentrated=True),)),
        published_intervals_by_assignment={
            (
                1,
                MONDAY,
            ): ((540, 600), (600, 660))
        },
    )
    assert block_limit_exclusions(week, lesson, assignment, member_log_ids=()) == []


@pytest.mark.parametrize("class_buildings", [{}, {10: 1}], ids=["no building", "the only building"])
def test_f5_r40_a_single_shift_block_excludes_a_lesson_after_the_turn(class_buildings) -> None:
    week = _block_week(
        class_building_ids=class_buildings,
        block_rules=BlockRules((AssignmentShape(1, single_shift=True),)),
        class_hours=ClassHourRules(lunch_turns=((None, ((620, 650),)),)),
        published_intervals_by_assignment={(1, MONDAY): ((540, 600),)},
    )

    excluded = block_limit_exclusions(
        week,
        _lesson(MONDAY, time(11), time(12)),
        (AssignmentFact(1, 10),),
        member_log_ids=(),
    )

    assert excluded == [_BLOCK_LIMIT]


def test_f5_r40_a_block_exception_relaxes_the_limit() -> None:
    week = _block_week(
        block_rules=BlockRules(
            (AssignmentShape(1, block_max=2),),
            exceptions=(BlockException(1, (MONDAY,), block_max=3),),
        ),
        published_intervals_by_assignment={
            (
                1,
                MONDAY,
            ): ((540, 600), (600, 660))
        },
    )

    assert (
        block_limit_exclusions(
            week,
            _lesson(MONDAY, time(11), time(12)),
            (AssignmentFact(1, 10),),
            member_log_ids=(),
        )
        == []
    )


def test_f5_r40_blocks_of_this_occurrence_do_not_count_but_other_blocks_do() -> None:
    week = _block_week(
        block_rules=BlockRules((AssignmentShape(1, block_max=1),)),
        block_intervals_by_assignment={
            (1, MONDAY): ((99, 540, 600), (100, 600, 660)),
        },
    )
    lesson = _lesson(MONDAY, time(11), time(12))
    assignment = (AssignmentFact(1, 10),)

    assert block_limit_exclusions(week, lesson, assignment, member_log_ids=(99, 100)) == []
    assert block_limit_exclusions(week, lesson, assignment, member_log_ids=(99,)) == [_BLOCK_LIMIT]


_CANDIDATE = CandidateFact(201, "Ana", 101, "Matemática")


def _order(candidates, week, *, missing=None, teachers=None):
    return ordered_candidates(
        candidates,
        week=week,
        missing_minutes=missing or {},
        teachers=teachers or {},
        lesson=_lesson(MONDAY),
        timeslot_id=1,
    )


def test_candidates_with_more_missing_minutes_come_first() -> None:
    late = CandidateFact(202, "Zé", 102, "Matemática")
    first = CandidateFact(201, "Ana", 101, "Matemática")

    assert _order((late, first), _week(), missing={101: 60, 102: 120}) == [late, first]


@pytest.mark.parametrize(
    "facts",
    [
        pytest.param(
            {"published_intervals_by_teacher": {201: ((MONDAY, 540, 600),)}}, id="published"
        ),
        pytest.param(
            {"block_intervals_by_teacher": {201: ((MONDAY, 540, 600),)}}, id="substitute-block"
        ),
        pytest.param(
            {
                "group_lessons": (
                    GroupLessonFact(
                        201,
                        None,
                        datetime(2026, 9, 21, 8, 0, tzinfo=UTC),
                        datetime(2026, 9, 21, 9, 0, tzinfo=UTC),
                    ),
                )
            },
            id="group-lesson",
        ),
    ],
)
def test_candidates_who_already_teach_that_day_come_first(facts) -> None:
    teaches = CandidateFact(201, "Zé", 101, "Matemática")
    free = CandidateFact(202, "Ana", 101, "Matemática")

    assert _order((free, teaches), _week(**facts)) == [teaches, free]


def test_candidates_not_in_adicionais_come_first() -> None:
    week = _week(availability_by_teacher={201: {(1, 1): 2}, 202: {(1, 1): 0}})
    teachers = {201: TeacherFact(201, True, None), 202: TeacherFact(202, True, None)}
    free = CandidateFact(201, "Zé", 101, "Matemática")
    additional = CandidateFact(202, "Ana", 101, "Matemática")

    assert _order((additional, free), week, teachers=teachers) == [free, additional]


def test_candidate_names_ignore_case_and_accents() -> None:
    alvaro = CandidateFact(202, "Álvaro", 101, "Matemática")
    bruno = CandidateFact(201, "Bruno", 101, "Matemática")

    assert _order((bruno, alvaro), _week()) == [alvaro, bruno]


def test_subject_name_then_teacher_id_make_the_order_total() -> None:
    maths = CandidateFact(202, "Ana", 101, "Matemática")
    biology = CandidateFact(201, "Ana", 102, "Biologia")

    assert _order((maths, biology), _week()) == [biology, maths]
    same_name = CandidateFact(203, "ANA", 101, "matemática")
    assert _order((maths, same_name), _week()) == [maths, same_name]
    assert candidate_name_key(maths) == ("ana", "matematica", 202, 101)


@pytest.mark.parametrize(
    ("missing", "joint", "teachers", "facts", "expected"),
    [
        pytest.param(
            {101: 720},
            False,
            {},
            {},
            "Faltam 12 h desta disciplina à turma. Não tem aulas neste dia.",
            id="twelve-hours",
        ),
        pytest.param(
            {101: 90},
            False,
            {},
            {},
            "Faltam 1,5 h desta disciplina à turma. Não tem aulas neste dia.",
            id="one-and-a-half-hours",
        ),
        pytest.param(
            {101: 120},
            True,
            {},
            {},
            "Faltam 2 h desta disciplina às turmas. Não tem aulas neste dia.",
            id="joint",
        ),
        pytest.param(
            {},
            False,
            {},
            {},
            "Esta disciplina não tem horas em falta. Não tem aulas neste dia.",
            id="none-missing",
        ),
        pytest.param(
            {},
            False,
            {},
            {"published_intervals_by_teacher": {201: ((MONDAY, 540, 600),)}},
            "Esta disciplina não tem horas em falta. Já tem aulas neste dia.",
            id="already-teaches",
        ),
        pytest.param(
            {101: 100},
            False,
            {},
            {},
            "Faltam 1,7 h desta disciplina à turma. Não tem aulas neste dia.",
            id="fifty-minute-lessons",
        ),
        pytest.param(
            {101: 60},
            False,
            {201: TeacherFact(201, True, None)},
            {"availability_by_teacher": {201: {(1, 1): 0}}},
            "Falta 1 h desta disciplina à turma. Não tem aulas neste dia. "
            "Marcou esta hora em Adicionais.",
            id="adicionais",
        ),
    ],
)
def test_candidate_justification_states_each_sentence(
    missing, joint, teachers, facts, expected
) -> None:
    sentence = candidate_justification(
        _CANDIDATE,
        week=_week(**facts),
        missing_minutes=missing,
        teachers=teachers,
        lesson=_lesson(MONDAY),
        timeslot_id=1,
        joint=joint,
    )

    assert sentence == expected


@pytest.mark.parametrize(
    ("own_hours", "lunch_required", "codes"),
    [
        pytest.param([(12, 13)], True, ["teacher_lunch"], id="the-lesson-takes-the-lunch"),
        pytest.param([(11, 12)], True, [], id="one-hour-stays-free"),
        pytest.param([(12, 13)], False, [], id="a-teacher-without-lunch"),
        pytest.param([(12, 13), (13, 14)], True, [], id="the-day-had-no-lunch-before"),
    ],
)
def test_the_lunch_counts_on_a_day_in_one_building(own_hours, lunch_required, codes) -> None:
    excluded = travel_exclusions(
        _lesson(MONDAY, time(13), time(14)),
        TeacherFact(TEACHER, False, None, lunch_required),
        timezone_name=TZ,
        travel_minutes=30,
        lunch_rule=LunchRule(time(12), time(14), 60),
        lunch_start=None,
        published_placements=[
            (normalize_period(MONDAY, time(start), time(end), TZ), 1) for start, end in own_hours
        ],
        group_placements=(),
        block_placements=(),
        proposed_building_id=1,
    )

    assert [row["code"] for row in excluded] == codes
