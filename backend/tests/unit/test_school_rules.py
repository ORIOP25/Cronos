"""Pure school rules (F4-D18..D26): vigency, state, validation and conflicts."""

from datetime import date, time, timedelta
from types import SimpleNamespace

import pytest

from app import schemas
from app.scheduler.domain.school_rules import (
    RuleKind,
    RuleState,
    RuleStatus,
    RuleStrength,
    RuleTarget,
    SchoolRule,
    SchoolRuleError,
    TargetKind,
    TargetRole,
    TaughtLesson,
    TeachingDay,
    effective_status,
    in_force_on,
    rule_conflicts,
    rule_sentence,
    state_on,
    validate_rule,
)
from app.services import school_rule_service

MONDAY = date(2027, 1, 4)
TEACHER_A = RuleTarget(TargetKind.TEACHER, 1)
TEACHER_B = RuleTarget(TargetKind.TEACHER, 3)
CLASS_B = RuleTarget(TargetKind.CLASS, 2)
BUILDING_1 = RuleTarget(TargetKind.BUILDING, 1)
BUILDING_2 = RuleTarget(TargetKind.BUILDING, 2)
SUBJECT = RuleTarget(TargetKind.SUBJECT, 3)
SUBJECT_9 = RuleTarget(TargetKind.SUBJECT, 9)
MODULE = RuleTarget(TargetKind.MODULE, 5)
ROOM = RuleTarget(TargetKind.ROOM, 7)
COURSE = RuleTarget(TargetKind.COURSE, 4)


def _hour(start: str, end: str) -> tuple[time, time]:
    return time.fromisoformat(start), time.fromisoformat(end)


FULL_DAY = tuple(_hour(f"{h:02d}:00", f"{h + 1:02d}:00") for h in range(9, 17))


def _day(offset: int) -> date:
    return MONDAY + timedelta(days=offset)


def _weekdays(weeks: int, intervals=None) -> list[TeachingDay]:
    intervals = intervals or {None: FULL_DAY}
    return [
        TeachingDay(_day(week * 7 + weekday), intervals)
        for week in range(weeks)
        for weekday in range(5)
    ]


def _rule(kind=RuleKind.UNAVAILABLE, targets=(TEACHER_A,), **fields) -> SchoolRule:
    fields.setdefault("target_count", len(targets))
    return SchoolRule(kind=kind, targets=targets, **fields)


def _hours(minimum: int, *, proportional=False, **fields) -> SchoolRule:
    params = {"min_minutes": minimum, "max_minutes": minimum, "proportional": proportional}
    return _rule(RuleKind.TEACHER_HOURS, params=params, **fields)


def _swap(from_day: date, to_day: date, targets=(TEACHER_A,)) -> SchoolRule:
    params = {"from_date": from_day.isoformat(), "to_date": to_day.isoformat()}
    return _rule(RuleKind.SWAP_DAY, targets, params=params)


# --------------------------------------------------------------- vigency


def test_f4_r11_rule_ends_on_its_last_day():
    rule = _rule(starts_on=_day(0), ends_on=_day(9))

    assert in_force_on(rule, _day(9)) is True
    assert in_force_on(rule, _day(10)) is False
    assert in_force_on(rule, _day(-1)) is False
    assert state_on(rule, _day(-1)) is RuleState.NOT_STARTED
    assert state_on(rule, _day(9)) is RuleState.IN_FORCE
    assert state_on(rule, _day(10)) is RuleState.ENDED


def test_rule_without_dates_never_ends_and_weekday_gaps_are_still_in_force():
    rule = _rule(weekdays=(0,))

    assert state_on(rule, date(2099, 1, 1)) is RuleState.IN_FORCE
    assert [in_force_on(rule, _day(offset)) for offset in (0, 1, 7)] == [True, False, True]
    assert state_on(rule, _day(1)) is RuleState.IN_FORCE


def test_rule_with_loose_dates_is_in_force_only_on_them():
    rule = _rule(dates=(_day(2), _day(9)))

    assert [in_force_on(rule, _day(offset)) for offset in (2, 3, 9)] == [True, False, True]
    assert state_on(rule, _day(1)) is RuleState.NOT_STARTED
    assert state_on(rule, _day(5)) is RuleState.IN_FORCE
    assert state_on(rule, _day(10)) is RuleState.ENDED


def test_f4_r45_fortnight_counts_from_its_own_anchor():
    anchor = _day(9)  # Wednesday of the second week
    rule = _rule(repeat_weeks=2, repeat_anchor=anchor)
    mondays = [_day(week * 7) for week in range(-2, 6)]

    assert [in_force_on(rule, day) for day in mondays] == [
        False,
        True,
        False,
        True,
        False,
        True,
        False,
        True,
    ]
    later = [day + timedelta(weeks=3) for day in mondays[:4]]
    assert [in_force_on(rule, day) for day in later] == [True, False, True, False]
    assert rule.repeat_anchor == anchor


@pytest.mark.parametrize("status", [RuleStatus.OFF, RuleStatus.TO_CONFIRM])
def test_only_active_rules_are_in_force(status):
    assert in_force_on(_rule(status=status), MONDAY) is False


def test_f4_r47_rule_missing_a_target_is_to_confirm():
    limited = _rule(targets=(TEACHER_A,), target_count=2)

    assert effective_status(limited) is RuleStatus.TO_CONFIRM
    assert in_force_on(limited, MONDAY) is False
    off = _rule(targets=(), target_count=1, status=RuleStatus.OFF)
    assert effective_status(off) is RuleStatus.OFF


def test_swap_day_is_in_force_exactly_on_its_two_dates():
    rule = _swap(_day(1), _day(3))

    assert [in_force_on(rule, _day(offset)) for offset in range(5)] == [
        False,
        True,
        False,
        True,
        False,
    ]
    assert state_on(rule, _day(0)) is RuleState.NOT_STARTED
    assert state_on(rule, _day(4)) is RuleState.ENDED


# --------------------------------------------------------------- validation


def _code(rule: SchoolRule) -> str:
    with pytest.raises(SchoolRuleError) as error:
        validate_rule(rule)
    return error.value.code


VALID_HOURS = {"min_minutes": 60}
VALID_SWAP = {"from_date": "2027-01-04", "to_date": "2027-01-05"}


@pytest.mark.parametrize(
    "rule",
    [
        _rule(),
        _rule(targets=(CLASS_B,)),
        _rule(targets=(TEACHER_A, RuleTarget(TargetKind.CLASS, 2, TargetRole.EXCEPT), BUILDING_1)),
        _rule(RuleKind.SWAP_DAY, (TEACHER_A, BUILDING_1), params=VALID_SWAP),
        _rule(RuleKind.NO_LESSONS, (SUBJECT, CLASS_B, TEACHER_A, BUILDING_1)),
        _rule(RuleKind.NO_LESSONS, (SUBJECT, MODULE), dates=(MONDAY,)),
        _rule(RuleKind.TEACHER_HOURS, (TEACHER_A, CLASS_B), params=VALID_HOURS),
        _rule(
            RuleKind.SUBJECT_WINDOW,
            (SUBJECT, CLASS_B, BUILDING_1),
            start_time=time(14),
            end_time=time(18),
            weekdays=(1, 4),
            starts_on=MONDAY,
            ends_on=_day(4),
        ),
        _rule(
            RuleKind.MAX_SIMULTANEOUS,
            (SUBJECT, SUBJECT_9),
            params={"max_teachers": 2},
            dates=(MONDAY,),
        ),
        _rule(
            RuleKind.BALANCE_CLASSES,
            (TEACHER_A, CLASS_B, RuleTarget(TargetKind.CLASS, 8)),
            params={"max_difference_minutes": 0},
            strength=RuleStrength.PREFERENCE,
            weekdays=(1,),
        ),
        _rule(
            RuleKind.PRIORITY_CLASSES,
            (TEACHER_A, CLASS_B),
            strength=RuleStrength.PREFERENCE,
            dates=(MONDAY,),
        ),
    ],
)
def test_supported_rules_are_accepted(rule):
    validate_rule(rule)


@pytest.mark.parametrize(
    ("rule", "code"),
    [
        (_rule(strength=RuleStrength.PREFERENCE), "STRENGTH_NOT_ALLOWED"),
        (
            _rule(RuleKind.PRIORITY_CLASSES, (TEACHER_A, CLASS_B)),
            "STRENGTH_NOT_ALLOWED",
        ),
        (
            _rule(
                RuleKind.PRIORITY_CLASSES,
                (TEACHER_A,),
                strength=RuleStrength.PREFERENCE,
            ),
            "TARGET_REQUIRED",
        ),
        (
            _rule(
                RuleKind.BALANCE_CLASSES,
                (TEACHER_A, CLASS_B),
                strength=RuleStrength.PREFERENCE,
                params={"max_difference_minutes": 60},
            ),
            "TARGET_REQUIRED",
        ),
        (
            _rule(
                RuleKind.BALANCE_CLASSES,
                (TEACHER_A, CLASS_B, RuleTarget(TargetKind.CLASS, 8)),
                strength=RuleStrength.PREFERENCE,
                params={"max_difference_minutes": 2401},
            ),
            "PARAM_INVALID",
        ),
        (_rule(starts_on=_day(1), ends_on=_day(0)), "DATE_RANGE_INVALID"),
        (_rule(start_time=time(9)), "TIME_RANGE_INVALID"),
        (_rule(start_time=time(10), end_time=time(10)), "TIME_RANGE_INVALID"),
        (_rule(repeat_weeks=3), "REPEAT_INVALID"),
        (_rule(repeat_weeks=2), "REPEAT_INVALID"),
        (_rule(weekdays=(7,)), "WEEKDAY_INVALID"),
        (_rule(dates=(MONDAY,), starts_on=MONDAY), "DATES_EXCLUSIVE"),
        (_rule(dates=(MONDAY,), weekdays=(0,)), "DATES_EXCLUSIVE"),
        (_rule(dates=(MONDAY,), repeat_weeks=2, repeat_anchor=MONDAY), "DATES_EXCLUSIVE"),
        (_rule(targets=(TEACHER_A, TEACHER_A)), "TARGET_REPEATED"),
        (_rule(targets=(BUILDING_1,)), "TARGET_REQUIRED"),
        (_rule(targets=(SUBJECT, TEACHER_A)), "TARGET_NOT_ALLOWED"),
        (
            _rule(targets=(CLASS_B, RuleTarget(TargetKind.CLASS, 4, TargetRole.EXCEPT))),
            "TARGET_NOT_ALLOWED",
        ),
        (_rule(params={"x": 1}), "PARAM_NOT_ALLOWED"),
        (_rule(RuleKind.SWAP_DAY, (CLASS_B,), params=VALID_SWAP), "TARGET_NOT_ALLOWED"),
        (_rule(RuleKind.SWAP_DAY, (BUILDING_1,), params=VALID_SWAP), "TARGET_REQUIRED"),
        (
            _rule(RuleKind.SWAP_DAY, (TEACHER_A, BUILDING_1, BUILDING_2), params=VALID_SWAP),
            "TARGET_TOO_MANY",
        ),
        (_rule(RuleKind.SWAP_DAY, params={"from_date": "2027-01-04"}), "PARAM_INVALID"),
        (
            _rule(RuleKind.SWAP_DAY, params={"from_date": "2027-01-04", "to_date": "2027-01-04"}),
            "PARAM_INVALID",
        ),
        (
            _rule(RuleKind.SWAP_DAY, params=VALID_SWAP, starts_on=MONDAY),
            "WHEN_NOT_ALLOWED",
        ),
        (
            _rule(RuleKind.SWAP_DAY, params=VALID_SWAP, start_time=time(9), end_time=time(10)),
            "WHEN_NOT_ALLOWED",
        ),
        (_rule(RuleKind.NO_LESSONS, (TEACHER_A,)), "TARGET_REQUIRED"),
        (
            _rule(RuleKind.NO_LESSONS, (SUBJECT, SUBJECT_9, MODULE)),
            "TARGET_TOO_MANY",
        ),
        (
            _rule(
                RuleKind.NO_LESSONS,
                (SUBJECT, MODULE, RuleTarget(TargetKind.MODULE, 6)),
            ),
            "TARGET_TOO_MANY",
        ),
        (
            _rule(
                RuleKind.NO_LESSONS,
                (SUBJECT, MODULE),
                start_time=time(9),
                end_time=time(10),
            ),
            "WHEN_NOT_ALLOWED",
        ),
        (
            _rule(RuleKind.SUBJECT_WINDOW, (SUBJECT,)),
            "TIME_RANGE_INVALID",
        ),
        (
            _rule(
                RuleKind.SUBJECT_WINDOW,
                (SUBJECT,),
                start_time=time(14),
                end_time=time(18),
                dates=(MONDAY,),
            ),
            "WHEN_NOT_ALLOWED",
        ),
        (
            _rule(
                RuleKind.SUBJECT_WINDOW,
                (SUBJECT,),
                start_time=time(14),
                end_time=time(18),
                repeat_weeks=2,
                repeat_anchor=MONDAY,
            ),
            "WHEN_NOT_ALLOWED",
        ),
        (
            _rule(
                RuleKind.SUBJECT_WINDOW,
                (SUBJECT, TEACHER_A),
                start_time=time(14),
                end_time=time(18),
            ),
            "TARGET_NOT_ALLOWED",
        ),
        (
            _rule(
                RuleKind.SUBJECT_WINDOW,
                (SUBJECT,),
                start_time=time(14),
                end_time=time(18),
                params={"x": 1},
            ),
            "PARAM_NOT_ALLOWED",
        ),
        (
            _rule(RuleKind.SUBJECT_WINDOW, (CLASS_B,), start_time=time(14), end_time=time(18)),
            "TARGET_REQUIRED",
        ),
        (
            _rule(RuleKind.MAX_SIMULTANEOUS, (SUBJECT,)),
            "PARAM_INVALID",
        ),
        (
            _rule(RuleKind.MAX_SIMULTANEOUS, (SUBJECT,), params={"max_teachers": 0}),
            "PARAM_INVALID",
        ),
        (
            _rule(RuleKind.MAX_SIMULTANEOUS, (SUBJECT,), params={"max_teachers": 51}),
            "PARAM_INVALID",
        ),
        (
            _rule(RuleKind.MAX_SIMULTANEOUS, (SUBJECT,), params={"max_teachers": True}),
            "PARAM_INVALID",
        ),
        (
            _rule(
                RuleKind.MAX_SIMULTANEOUS,
                (SUBJECT,),
                params={"max_teachers": 2},
                start_time=time(9),
                end_time=time(10),
            ),
            "WHEN_NOT_ALLOWED",
        ),
        (
            _rule(
                RuleKind.MAX_SIMULTANEOUS,
                (SUBJECT, TEACHER_A),
                params={"max_teachers": 2},
            ),
            "TARGET_NOT_ALLOWED",
        ),
        (_rule(RuleKind.TEACHER_HOURS, params={}), "PARAM_INVALID"),
        (_rule(RuleKind.TEACHER_HOURS, params={"min_minutes": 0}), "PARAM_INVALID"),
        (_rule(RuleKind.TEACHER_HOURS, params={"min_minutes": True}), "PARAM_INVALID"),
        (
            _rule(RuleKind.TEACHER_HOURS, params={"min_minutes": 90, "max_minutes": 60}),
            "PARAM_INVALID",
        ),
        (
            _rule(RuleKind.TEACHER_HOURS, params={"min_minutes": 60, "proportional": "yes"}),
            "PARAM_INVALID",
        ),
        (
            _rule(
                RuleKind.TEACHER_HOURS,
                (TEACHER_A, RuleTarget(TargetKind.TEACHER, 9)),
                params=VALID_HOURS,
            ),
            "TARGET_TOO_MANY",
        ),
        (
            _rule(
                RuleKind.TEACHER_HOURS,
                params=VALID_HOURS,
                start_time=time(9),
                end_time=time(10),
            ),
            "WHEN_NOT_ALLOWED",
        ),
    ],
)
def test_invalid_rules_report_a_stable_code(rule, code):
    assert _code(rule) == code


def test_schema_delegates_validation_to_the_domain():
    command = schemas.SchoolRuleCreate(
        kind="UNAVAILABLE", targets=[{"kind": "teacher", "id": 1}], weekdays=[0]
    )
    assert (command.strength, command.status) == (RuleStrength.HARD, RuleStatus.ACTIVE)

    with pytest.raises(ValueError) as error:
        schemas.SchoolRuleUpdate(kind="UNAVAILABLE", targets=[{"kind": "building", "id": 1}])
    assert error.value.errors()[0]["ctx"]["error"].code == "TARGET_REQUIRED"


def test_new_rule_kinds_have_portuguese_sentences():
    names = {
        (TargetKind.SUBJECT, 3): "Matemática",
        (TargetKind.CLASS, 2): "B",
        (TargetKind.BUILDING, 1): "Central",
        (TargetKind.MODULE, 5): "Módulo B",
    }
    window = _rule(
        RuleKind.SUBJECT_WINDOW,
        (SUBJECT, CLASS_B, BUILDING_1),
        start_time=time(14),
        end_time=time(18),
        weekdays=(1,),
        starts_on=MONDAY,
        ends_on=_day(4),
    )
    module = _rule(RuleKind.NO_LESSONS, (SUBJECT, MODULE), dates=(MONDAY,))
    simultaneous = _rule(
        RuleKind.MAX_SIMULTANEOUS,
        (SUBJECT,),
        params={"max_teachers": 2},
        dates=(MONDAY,),
    )

    assert rule_sentence(window, names) == (
        "Só há aulas de Matemática na turma B das 14:00 às 18:00, "
        "de 04/01/2027 a 08/01/2027, às terças-feiras, no edifício Central"
    )
    assert rule_sentence(module, names) == (
        "Não há aulas de Matemática, módulo Módulo B no dia 04/01/2027"
    )
    assert rule_sentence(simultaneous, names) == (
        "No máximo 2 professores de Matemática dão aulas ao mesmo tempo no dia 04/01/2027"
    )


@pytest.mark.parametrize(
    "rule",
    [
        _rule(RuleKind.ROOM_REQUIRED, (TEACHER_A, ROOM), params={"technological_only": True}),
        _rule(RuleKind.ROOM_REQUIRED, (CLASS_B, ROOM)),
        _rule(RuleKind.ROOM_REQUIRED, (SUBJECT, ROOM)),
        _rule(RuleKind.ROOM_REQUIRED, (COURSE, ROOM)),
        _rule(
            RuleKind.ROOM_PREFERRED,
            (TEACHER_A, ROOM),
            params={"room_order": [7]},
            strength=RuleStrength.PREFERENCE,
        ),
        _rule(RuleKind.ROOM_RESERVED, (COURSE, ROOM)),
        _rule(RuleKind.ROOM_FORBIDDEN, (ROOM,)),
        _rule(RuleKind.ROOM_FORBIDDEN, (TEACHER_A, ROOM), dates=(MONDAY,)),
        _rule(
            RuleKind.ROOM_EXCEPTION,
            (TEACHER_A, CLASS_B, SUBJECT),
            params={"other_rooms": True},
            dates=(MONDAY,),
        ),
        _rule(
            RuleKind.ROOM_EXCEPTION,
            (TEACHER_A, CLASS_B),
            params={"other_rooms": True, "without_computers": True},
            starts_on=MONDAY,
            ends_on=_day(4),
        ),
    ],
)
def test_room_rules_are_accepted(rule):
    validate_rule(rule)


@pytest.mark.parametrize(
    ("rule", "code"),
    [
        (_rule(RuleKind.ROOM_REQUIRED, (ROOM,)), "TARGET_REQUIRED"),
        (
            _rule(
                RuleKind.ROOM_REQUIRED, (ROOM, RuleTarget(TargetKind.CLASS, 2, TargetRole.EXCEPT))
            ),
            "TARGET_REQUIRED",
        ),
        (_rule(RuleKind.ROOM_REQUIRED, (TEACHER_A,)), "TARGET_REQUIRED"),
        (
            _rule(RuleKind.ROOM_PREFERRED, (TEACHER_A,), strength=RuleStrength.PREFERENCE),
            "TARGET_REQUIRED",
        ),
        (_rule(RuleKind.ROOM_RESERVED, (ROOM,)), "TARGET_REQUIRED"),
        (
            _rule(
                RuleKind.ROOM_FORBIDDEN, (ROOM, RuleTarget(TargetKind.CLASS, 2, TargetRole.EXCEPT))
            ),
            "TARGET_NOT_ALLOWED",
        ),
        (
            _rule(RuleKind.ROOM_REQUIRED, (TEACHER_A, ROOM), strength=RuleStrength.PREFERENCE),
            "STRENGTH_NOT_ALLOWED",
        ),
        (
            _rule(RuleKind.ROOM_REQUIRED, (TEACHER_A, ROOM), params={"technological_only": "yes"}),
            "PARAM_INVALID",
        ),
        (
            _rule(RuleKind.ROOM_EXCEPTION, (TEACHER_A,), params={}),
            "PARAM_INVALID",
        ),
        (
            _rule(
                RuleKind.ROOM_EXCEPTION,
                (TEACHER_A,),
                params={"other_rooms": False, "without_computers": False},
            ),
            "PARAM_INVALID",
        ),
        (
            _rule(
                RuleKind.ROOM_EXCEPTION,
                (TEACHER_A,),
                params={"other_rooms": "yes"},
            ),
            "PARAM_INVALID",
        ),
        (
            _rule(RuleKind.ROOM_EXCEPTION, (COURSE,), params={"other_rooms": True}),
            "TARGET_NOT_ALLOWED",
        ),
        (
            _rule(RuleKind.ROOM_EXCEPTION, (TEACHER_A, ROOM), params={"other_rooms": True}),
            "TARGET_NOT_ALLOWED",
        ),
        (
            _rule(RuleKind.ROOM_EXCEPTION, (ROOM,), params={"other_rooms": True}),
            "TARGET_NOT_ALLOWED",
        ),
        (
            _rule(RuleKind.ROOM_REQUIRED, (TEACHER_A, ROOM), start_time=time(9), end_time=time(10)),
            "WHEN_NOT_ALLOWED",
        ),
        (
            _rule(RuleKind.ROOM_FORBIDDEN, (ROOM,), start_time=time(9), end_time=time(10)),
            "WHEN_NOT_ALLOWED",
        ),
        (
            _rule(
                RuleKind.ROOM_EXCEPTION,
                (TEACHER_A,),
                params={"other_rooms": True},
                start_time=time(9),
                end_time=time(10),
            ),
            "WHEN_NOT_ALLOWED",
        ),
        (
            _rule(
                RuleKind.ROOM_PREFERRED,
                (TEACHER_A, ROOM),
                strength=RuleStrength.PREFERENCE,
                params={},
            ),
            "PARAM_INVALID",
        ),
        (
            _rule(
                RuleKind.ROOM_PREFERRED,
                (TEACHER_A, ROOM),
                strength=RuleStrength.PREFERENCE,
                params={"room_order": [7, 7]},
            ),
            "PARAM_INVALID",
        ),
        (
            _rule(
                RuleKind.ROOM_PREFERRED,
                (TEACHER_A, ROOM),
                strength=RuleStrength.PREFERENCE,
                params={"room_order": [8]},
            ),
            "PARAM_INVALID",
        ),
        (
            _rule(
                RuleKind.ROOM_PREFERRED,
                (TEACHER_A, ROOM),
                strength=RuleStrength.PREFERENCE,
                params={"room_order": ["7"]},
            ),
            "PARAM_INVALID",
        ),
        (
            _rule(
                RuleKind.ROOM_PREFERRED,
                (TEACHER_A, ROOM),
                strength=RuleStrength.PREFERENCE,
                params={"room_order": [7], "x": 1},
            ),
            "PARAM_NOT_ALLOWED",
        ),
        (
            _rule(
                RuleKind.ROOM_REQUIRED,
                (TEACHER_A, RuleTarget(TargetKind.BUILDING, 1), ROOM),
            ),
            "TARGET_NOT_ALLOWED",
        ),
    ],
)
def test_invalid_room_rules_report_a_stable_code(rule, code):
    assert _code(rule) == code


def test_room_rules_read_as_portuguese_sentences():
    names = {
        (TargetKind.TEACHER, 1): "Ana",
        (TargetKind.ROOM, 7): "Sala 7",
    }
    required = _rule(RuleKind.ROOM_REQUIRED, (TEACHER_A, ROOM), dates=(MONDAY,))
    preferred = _rule(
        RuleKind.ROOM_PREFERRED,
        (TEACHER_A, ROOM),
        strength=RuleStrength.PREFERENCE,
        params={"room_order": [7]},
        dates=(MONDAY,),
    )
    reserved = _rule(RuleKind.ROOM_RESERVED, (TEACHER_A, ROOM), dates=(MONDAY,))
    forbidden = _rule(RuleKind.ROOM_FORBIDDEN, (ROOM,), dates=(MONDAY,))
    exception = _rule(
        RuleKind.ROOM_EXCEPTION,
        (TEACHER_A,),
        params={"other_rooms": True, "without_computers": True},
        dates=(MONDAY,),
    )

    assert rule_sentence(required, names) == (
        "As aulas com Ana são só na sala Sala 7 no dia 04/01/2027"
    )
    assert rule_sentence(preferred, names) == (
        "As aulas com Ana preferem a sala Sala 7 no dia 04/01/2027"
    )
    assert rule_sentence(reserved, names) == (
        "A sala Sala 7 está reservada para as aulas com Ana no dia 04/01/2027"
    )
    assert rule_sentence(forbidden, names) == ("Ninguém pode usar a sala Sala 7 no dia 04/01/2027")
    assert rule_sentence(exception, names) == (
        "Exceção de sala com Ana: as salas obrigatórias passam a preferidas, "
        "não são precisos computadores no dia 04/01/2027"
    )


def test_read_schema_carries_effective_status_and_state():
    rule = _rule(targets=(TEACHER_A,), target_count=2, id=7, ends_on=_day(0))

    read = schemas.SchoolRuleRead.from_rule(rule, organization_id=3, today=_day(1))

    assert (read.id, read.organization_id) == (7, 3)
    assert (read.status, read.effective_status) == (RuleStatus.ACTIVE, RuleStatus.TO_CONFIRM)
    assert read.state is RuleState.ENDED
    assert [(target.kind, target.id) for target in read.targets] == [(TargetKind.TEACHER, 1)]


# --------------------------------------------------------------- conflicts


@pytest.mark.parametrize(
    ("first", "last"),
    [(0, 9), (1, 10)],
    ids=["contains-a-full-week", "tuesday-to-thursday-of-next-week"],
)
def test_f4_r36_unavailability_against_exact_hours_is_one_pair(first, last):
    away = _rule(starts_on=_day(first), ends_on=_day(last))
    same_period = _hours(720, starts_on=_day(first), ends_on=_day(last))
    whole_weeks = _hours(720, starts_on=_day(0), ends_on=_day(11))

    assert rule_conflicts([away, same_period], _weekdays(2)) == ((same_period, away),)
    assert rule_conflicts([away, whole_weeks], _weekdays(2)) == ((whole_weeks, away),)


def test_f4_r36_mornings_off_leave_enough_hours():
    mornings = _rule(start_time=time(9), end_time=time(13))

    assert rule_conflicts([mornings, _hours(720)], _weekdays(2)) == ()


@pytest.mark.parametrize(
    ("block", "buildings", "minimum", "conflicts"),
    [
        (("08:30", "10:00"), (), 360, True),
        (("08:30", "10:00"), (), 300, False),
        (("08:30", "10:00"), (BUILDING_2,), 600, False),
        (("08:30", "10:00"), (BUILDING_2,), 601, False),  # impossible without the rule
    ],
)
def test_f4_r36_each_building_has_its_own_hours(block, buildings, minimum, conflicts):
    days = _weekdays(
        1,
        {
            1: (_hour("09:00", "10:00"), _hour("10:10", "11:10")),
            2: (_hour("08:30", "09:30"), _hour("09:40", "10:40")),
        },
    )
    start, end = _hour(*block)
    away = _rule(targets=(TEACHER_A, *buildings), start_time=start, end_time=end)
    hours = _hours(minimum)

    assert rule_conflicts([hours, away], days) == (((hours, away),) if conflicts else ())


CLASS_A = RuleTarget(TargetKind.CLASS, 1)


def _window(start: int, end: int, *targets: RuleTarget, **fields) -> SchoolRule:
    return _rule(
        RuleKind.SUBJECT_WINDOW,
        (SUBJECT, *targets),
        start_time=time(start),
        end_time=time(end),
        **fields,
    )


def _fixed(*targets: RuleTarget, lessons: int | None = None, **fields) -> SchoolRule:
    fields.setdefault("start_time", time(14))
    fields.setdefault("end_time", time(16))
    targets = targets or (TEACHER_A, CLASS_A, SUBJECT)
    params = {} if lessons is None else {"lessons": lessons}
    return _rule(RuleKind.FIXED_LESSON, targets, params=params, **fields)


@pytest.mark.parametrize(
    ("fixed", "windows", "conflicts"),
    [
        (_fixed(), [_window(9, 13)], True),
        (_fixed(), [_window(9, 13), _window(13, 17)], False),
        (_fixed(start_time=time(12), end_time=time(14)), [_window(9, 13), _window(13, 17)], False),
        (_fixed(), [_window(9, 17, weekdays=(0,))], True),
        (_fixed(weekdays=(0,)), [_window(9, 17, weekdays=(0,))], False),
        (_fixed(TEACHER_A, CLASS_A), [_window(9, 13)], False),
        (_fixed(TEACHER_A, CLASS_A, SUBJECT_9), [_window(9, 13)], False),
        (_fixed(), [_window(9, 13, CLASS_B)], False),
        (_fixed(), [_window(9, 13, RuleTarget(TargetKind.CLASS, 1, TargetRole.EXCEPT))], False),
        (_fixed(), [_window(9, 13, starts_on=_day(30))], False),
        (_fixed(), [_window(9, 13, status=RuleStatus.OFF)], False),
        # The domain does not know where the class is: a window of a building says nothing.
        (_fixed(), [_window(9, 13, BUILDING_1)], False),
        (_fixed(), [_window(9, 13), _window(13, 17, BUILDING_1)], False),
        (_fixed(lessons=2, start_time=time(11)), [_window(9, 13)], False),
        (_fixed(lessons=3, start_time=time(11)), [_window(9, 13)], True),
        (_fixed(TEACHER_A, CLASS_A, SUBJECT, BUILDING_1), [_window(9, 13)], True),
    ],
    ids=[
        "hours-closed",
        "second-window-opens-them",
        "across-two-windows",
        "other-weekdays-closed",
        "same-weekday",
        "no-subject",
        "other-subject",
        "other-class",
        "class-excepted",
        "window-not-yet",
        "window-off",
        "window-of-a-building",
        "building-window-may-open",
        "enough-open-lessons",
        "too-few-open-lessons",
        "outside-activity",
    ],
)
def test_fixed_lesson_against_the_hours_of_its_subject(fixed, windows, conflicts):
    found = rule_conflicts([fixed, *windows], _weekdays(1))

    assert bool(found) is conflicts
    assert all(pair[0] is fixed and pair[1] in windows for pair in found)


# Building 1 starts at 09:00 and 10:10, building 2 at 08:30 and 09:40.
TWO_GRIDS = {
    1: (_hour("09:00", "10:00"), _hour("10:10", "11:10")),
    2: (_hour("08:30", "09:30"), _hour("09:40", "10:40")),
}
LATE_IN_1 = {"start_time": time(10), "end_time": time(12)}
IN_1 = (TEACHER_A, CLASS_A, SUBJECT, BUILDING_1)


def _early(*targets: RuleTarget) -> SchoolRule:
    return _window(9, 10, *(targets or (BUILDING_1,)))


@pytest.mark.parametrize(
    ("fixed", "windows", "home", "conflicts"),
    [
        (_fixed(**LATE_IN_1), [_early()], 1, True),
        (_fixed(**LATE_IN_1), [_early()], 2, False),
        (_fixed(*IN_1, **LATE_IN_1), [_early()], 1, True),
        # Like the translation, the window follows the class, not the place.
        (_fixed(*IN_1, **LATE_IN_1), [_early()], 2, False),
        (_fixed(**LATE_IN_1), [_early(), _window(10, 12, BUILDING_1)], 1, False),
        (_fixed(**LATE_IN_1), [_early(), _window(10, 12)], 1, False),
        (_fixed(**LATE_IN_1), [_early(), _window(10, 12, BUILDING_2)], 1, True),
        # 09:40 of building 2 is a slot of this window; building 1 has none before 10:10.
        (_fixed(start_time=time(9, 30), end_time=time(11)), [_early(BUILDING_2)], 2, True),
    ],
    ids=[
        "class-in-the-building",
        "class-elsewhere",
        "outside-activity",
        "place-only",
        "opened-by-the-building",
        "opened-by-the-school",
        "opened-only-elsewhere",
        "grid-of-the-building",
    ],
)
def test_fixed_lesson_against_the_subject_hours_of_a_building(fixed, windows, home, conflicts):
    days = _weekdays(1, TWO_GRIDS)

    found = rule_conflicts([fixed, *windows], days, building_on=lambda class_id, day: home)

    assert bool(found) is conflicts


@pytest.mark.parametrize(("minimum", "conflicts"), [(60, False), (61, True)])
def test_f4_r29_overlap_is_by_real_half_open_clock_time(minimum, conflicts):
    day = TeachingDay(
        MONDAY,
        {
            None: (
                _hour("08:30", "09:30"),
                _hour("09:40", "10:40"),
                _hour("10:00", "11:00"),
            )
        },
    )
    away = _rule(start_time=time(9), end_time=time(10))

    assert bool(rule_conflicts([_hours(minimum), away], [day])) is conflicts


def test_proportional_minimum_follows_the_teaching_days_of_the_week():
    days = _weekdays(1)[:4]
    away = _rule(dates=(_day(0), _day(1)))  # 960 minutes left

    # 1200 x 4 / 5 = 960 fits; 1201 x 4 / 5 does not.
    assert rule_conflicts([_hours(1200, proportional=True), away], days) == ()
    assert len(rule_conflicts([_hours(1201, proportional=True), away], days)) == 1
    assert len(rule_conflicts([_hours(1200), away], days)) == 1


@pytest.mark.parametrize(
    "other",
    [
        _rule(status=RuleStatus.OFF),
        _rule(target_count=2),
        _rule(targets=(TEACHER_A, CLASS_B)),
        _rule(targets=(CLASS_B,)),
        _rule(targets=(RuleTarget(TargetKind.TEACHER, 9),)),
        _rule(starts_on=_day(30)),
    ],
    ids=["off", "to-confirm", "class-limited", "class-only", "other-teacher", "not-in-force"],
)
def test_rules_that_do_not_block_the_teacher_never_conflict(other):
    assert rule_conflicts([_hours(720), other], _weekdays(1)) == ()


def test_f4_r12_equal_rules_do_not_conflict_and_are_both_in_force():
    first = _rule(starts_on=_day(0), ends_on=_day(4))
    second = _rule(starts_on=_day(2), ends_on=_day(8))

    assert rule_conflicts([first, second], _weekdays(2)) == ()
    assert [in_force_on(rule, _day(3)) for rule in (first, second)] == [True, True]


def test_swap_day_onto_a_blocked_date_is_a_conflict():
    swap = _swap(_day(0), _day(1))
    morning = _rule(dates=(_day(1),), start_time=time(9), end_time=time(13))
    afternoon = _rule(dates=(_day(1),), start_time=time(13), end_time=time(17))

    assert rule_conflicts([swap, morning], _weekdays(1)) == ()
    assert rule_conflicts([morning, swap, afternoon], _weekdays(1)) == (
        (swap, morning),
        (swap, afternoon),
    )
    assert rule_conflicts([swap, _rule(dates=(_day(0),))], _weekdays(1)) == ()


@pytest.mark.parametrize("value", ["2027-1-4", "20270104", "2027-W01-1", 20270104])
def test_swap_day_accepts_only_canonical_iso_dates(value):
    params = {"from_date": value, "to_date": "2027-01-05"}

    assert _code(_rule(RuleKind.SWAP_DAY, params=params)) == "PARAM_INVALID"


@pytest.mark.parametrize("times", [("09:00Z", "10:00Z"), ("09:00", "10:00+01:00")])
def test_times_with_a_time_zone_are_refused(times):
    start, end = (time.fromisoformat(value) for value in times)

    assert _code(_rule(start_time=start, end_time=end)) == "TIME_RANGE_INVALID"


@pytest.mark.parametrize(
    "fields",
    [
        {"starts_on": _day(0), "ends_on": _day(0), "weekdays": (1,)},
        {"starts_on": _day(7), "ends_on": _day(11), "repeat_weeks": 2, "repeat_anchor": _day(0)},
    ],
    ids=["no-such-weekday", "only-the-off-week"],
)
def test_a_rule_that_can_never_be_in_force_is_refused(fields):
    assert _code(_rule(**fields)) == "NEVER_IN_FORCE"


def test_a_rule_with_one_matching_day_or_an_open_end_is_accepted():
    validate_rule(_rule(starts_on=_day(0), ends_on=_day(1), weekdays=(1,)))
    validate_rule(_rule(starts_on=_day(0), weekdays=(1,)))


LONGER_SECOND_BUILDING = {
    1: (_hour("09:00", "10:00"), _hour("10:10", "11:10")),
    2: (_hour("08:30", "09:30"), _hour("09:40", "10:40"), _hour("10:50", "11:50")),
}


@pytest.mark.parametrize(("minimum", "conflicts"), [(600, False), (601, True)])
def test_f4_r36_a_building_limited_unavailability_can_conflict(minimum, conflicts):
    days = _weekdays(1, LONGER_SECOND_BUILDING)
    away = _rule(targets=(TEACHER_A, BUILDING_2))  # 900 possible, 600 left in building 1
    hours = _hours(minimum)

    assert rule_conflicts([hours, away], days) == (((hours, away),) if conflicts else ())


def test_swap_day_to_a_building_only_needs_that_building_blocked():
    days = _weekdays(1, LONGER_SECOND_BUILDING)
    swap = _swap(_day(0), _day(1), targets=(TEACHER_A, BUILDING_2))
    there = _rule(targets=(TEACHER_A, BUILDING_2), dates=(_day(1),))
    elsewhere = _rule(targets=(TEACHER_A, BUILDING_1), dates=(_day(1),))

    assert rule_conflicts([swap, there], days) == ((swap, there),)
    assert rule_conflicts([swap, elsewhere], days) == ()


def test_swapping_two_days_into_each_other_blocks_both_and_is_one_pair():
    there = _swap(_day(0), _day(2))
    back = _swap(_day(2), _day(0))
    other_teacher = _swap(_day(2), _day(0), targets=(TEACHER_B,))

    assert rule_conflicts([there, back, other_teacher], _weekdays(1)) == ((there, back),)
    # A week that is not in the teaching days reports nothing.
    assert rule_conflicts([there, back], _weekdays(1)[:0]) == ()


def test_conflicts_whose_blocked_days_are_past_are_not_reported():
    monday, friday = _day(0), _day(4)
    away = _rule(dates=(monday,))
    later = _rule(dates=(friday,))
    swap = _swap(_day(1), monday)

    assert rule_conflicts([_hours(2400), away], _weekdays(1), since=friday) == ()
    assert rule_conflicts([swap, away], _weekdays(1), since=friday) == ()
    assert len(rule_conflicts([swap, away], _weekdays(1), since=monday)) == 1
    # The minutes still count the whole week: Monday is gone, and it still counts as lost.
    hours = _hours(1500)
    assert rule_conflicts([hours, away, later], _weekdays(1), since=_day(2)) == ((hours, later),)


def test_teacher_limits_of_a_calendar_without_periods_are_empty():
    calendar = SimpleNamespace(periods_by_date={})

    assert school_rule_service._teacher_limits(_hours(60), calendar, []) == ()


def test_class_order_rules_have_portuguese_sentences():
    names = {
        (TargetKind.TEACHER, 1): "Ana Exemplo",
        (TargetKind.CLASS, 2): "B",
        (TargetKind.CLASS, 8): "C",
    }
    classes = (TEACHER_A, CLASS_B, RuleTarget(TargetKind.CLASS, 8))
    balance = _rule(
        RuleKind.BALANCE_CLASSES,
        classes,
        strength=RuleStrength.PREFERENCE,
        params={"max_difference_minutes": 60},
    )
    priority = _rule(
        RuleKind.PRIORITY_CLASSES, classes, strength=RuleStrength.PREFERENCE, weekdays=(3,)
    )

    assert rule_sentence(balance, names) == (
        "Ana Exemplo reparte as horas entre as turmas B e C: "
        "no máximo 1 hora de diferença por semana"
    )
    assert rule_sentence(priority, names) == (
        "Ana Exemplo dá prioridade às turmas B e C às quintas-feiras"
    )


def test_a_balance_without_difference_says_so():
    names = {
        (TargetKind.TEACHER, 1): "Ana Exemplo",
        (TargetKind.CLASS, 2): "B",
        (TargetKind.CLASS, 8): "C",
    }
    balance = _rule(
        RuleKind.BALANCE_CLASSES,
        (TEACHER_A, CLASS_B, RuleTarget(TargetKind.CLASS, 8)),
        strength=RuleStrength.PREFERENCE,
        params={"max_difference_minutes": 0},
    )

    assert rule_sentence(balance, names) == (
        "Ana Exemplo reparte as horas entre as turmas B e C: sem diferença de horas por semana"
    )


TAUGHT_3 = TaughtLesson(1, 3, frozenset({1}))
TAUGHT_9 = TaughtLesson(1, 9, frozenset({1}))
JOINT_3 = TaughtLesson(1, 3, frozenset({1, 2}))
OF_9 = RuleTarget(TargetKind.SUBJECT, 9)
NO_SUBJECT = (TEACHER_A, CLASS_A)


def _window_of_9(start: int, end: int) -> SchoolRule:
    return _rule(RuleKind.SUBJECT_WINDOW, (OF_9,), start_time=time(start), end_time=time(end))


@pytest.mark.parametrize(
    ("fixed", "windows", "taught", "home", "conflicts"),
    [
        (_fixed(*NO_SUBJECT), [_window(9, 13)], [TAUGHT_3], None, True),
        (_fixed(*NO_SUBJECT), [_window(9, 13)], [TAUGHT_3, TAUGHT_9], None, False),
        (
            _fixed(*NO_SUBJECT),
            [_window(9, 13), _window_of_9(9, 13)],
            [TAUGHT_3, TAUGHT_9],
            None,
            True,
        ),
        (_fixed(*NO_SUBJECT), [_window(9, 13)], [TaughtLesson(3, 3, frozenset({1}))], None, False),
        (_fixed(*NO_SUBJECT, BUILDING_1), [_window(9, 13)], [TAUGHT_3], None, True),
        (_fixed(), [_window(9, 13)], [TAUGHT_3, TAUGHT_9], None, True),
        (_fixed(), [_window(9, 13, CLASS_B)], [JOINT_3], None, True),
        (_fixed(), [_window(9, 13, BUILDING_1)], [TAUGHT_3], 1, True),
        (_fixed(*NO_SUBJECT), [_window(9, 13, BUILDING_1)], [TAUGHT_3, TAUGHT_9], 1, False),
    ],
    ids=[
        "no-subject-closed",
        "one-of-two-subjects-open",
        "both-subjects-closed",
        "another-teacher",
        "outside-activity-without-subject",
        "only-the-named-subject-counts",
        "other-class-of-a-joint-lesson",
        "window-of-a-building",
        "building-window-leaves-the-other-subject",
    ],
)
def test_fixed_lesson_against_what_the_teacher_gives_the_class(
    fixed, windows, taught, home, conflicts
):
    building_on = None if home is None else lambda class_id, day: home

    found = rule_conflicts([fixed, *windows], _weekdays(1), building_on=building_on, taught=taught)

    assert bool(found) is conflicts


def test_a_fixed_lesson_that_lost_its_class_closes_nothing():
    fixed = _fixed(TEACHER_A, SUBJECT, target_count=3)

    assert rule_conflicts([fixed, _window(9, 13)], _weekdays(1)) == ()
