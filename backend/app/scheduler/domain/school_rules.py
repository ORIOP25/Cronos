"""School rules with dates (F4-D18..D26, W01..W03): pure values and decisions.

A rule says who, what and when. ``in_force_on`` is the single answer to "does
this rule apply on this day"; ``validate_rule`` is the single answer to "is
this rule well formed". Weekdays follow ``date.weekday()`` (Monday is 0), as
timeslots and availability marks do.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, time, timedelta
from enum import StrEnum
from fractions import Fraction
from itertools import combinations, groupby
from typing import Any

from .availability_marks import alternation_week


class RuleKind(StrEnum):
    UNAVAILABLE = "UNAVAILABLE"
    SWAP_DAY = "SWAP_DAY"
    NO_LESSONS = "NO_LESSONS"
    SUBJECT_WINDOW = "SUBJECT_WINDOW"
    ROLE_MARGIN = "ROLE_MARGIN"
    TEACHER_HOURS = "TEACHER_HOURS"
    TEACHER_DAYS = "TEACHER_DAYS"
    MAX_SIMULTANEOUS = "MAX_SIMULTANEOUS"
    BLOCK_EXCEPTION = "BLOCK_EXCEPTION"
    BALANCE_CLASSES = "BALANCE_CLASSES"
    PRIORITY_CLASSES = "PRIORITY_CLASSES"
    ROOM_REQUIRED = "ROOM_REQUIRED"
    ROOM_PREFERRED = "ROOM_PREFERRED"
    ROOM_RESERVED = "ROOM_RESERVED"
    ROOM_FORBIDDEN = "ROOM_FORBIDDEN"
    ROOM_EXCEPTION = "ROOM_EXCEPTION"
    FIXED_LESSON = "FIXED_LESSON"


class RuleStrength(StrEnum):
    HARD = "HARD"
    PREFERENCE = "PREFERENCE"


class RuleStatus(StrEnum):
    ACTIVE = "ACTIVE"
    OFF = "OFF"
    TO_CONFIRM = "TO_CONFIRM"


class RuleState(StrEnum):
    """Where today falls against the dates of a rule. Computed, never stored."""

    NOT_STARTED = "NOT_STARTED"
    IN_FORCE = "IN_FORCE"
    ENDED = "ENDED"


class TargetKind(StrEnum):
    TEACHER = "teacher"
    CLASS = "class"
    SUBJECT = "subject"
    MODULE = "module"
    COURSE = "course"
    ROOM = "room"
    BUILDING = "building"


class TargetRole(StrEnum):
    INCLUDE = "INCLUDE"
    EXCEPT = "EXCEPT"


@dataclass(frozen=True)
class RuleTarget:
    kind: TargetKind
    id: int
    role: TargetRole = TargetRole.INCLUDE


@dataclass(frozen=True)
class SchoolRule:
    """``target_count`` is how many targets the rule had when it was saved."""

    kind: RuleKind
    targets: tuple[RuleTarget, ...]
    target_count: int
    strength: RuleStrength = RuleStrength.HARD
    status: RuleStatus = RuleStatus.ACTIVE
    starts_on: date | None = None
    ends_on: date | None = None
    weekdays: tuple[int, ...] = ()
    dates: tuple[date, ...] = ()
    repeat_weeks: int = 1
    repeat_anchor: date | None = None
    start_time: time | None = None
    end_time: time | None = None
    params: Mapping[str, Any] = field(default_factory=dict)
    id: int | None = None

    def ids(self, kind: TargetKind, role: TargetRole = TargetRole.INCLUDE) -> frozenset[int]:
        return frozenset(t.id for t in self.targets if t.kind is kind and t.role is role)


@dataclass(frozen=True)
class TeachingDay:
    """The lesson intervals of one teaching day, per building (None: no buildings)."""

    day: date
    intervals: Mapping[int | None, tuple[tuple[time, time], ...]]


# ------------------------------------------------------------------ vigency


def effective_status(rule: SchoolRule) -> RuleStatus:
    """A rule that lost a target must be confirmed, never silently widened (F4-R47)."""
    if rule.status is RuleStatus.ACTIVE and len(rule.targets) < rule.target_count:
        return RuleStatus.TO_CONFIRM
    return rule.status


def _loose_dates(rule: SchoolRule) -> tuple[date, ...]:
    if rule.kind is RuleKind.SWAP_DAY:
        return tuple(date.fromisoformat(rule.params[key]) for key in ("from_date", "to_date"))
    return rule.dates


def in_force_on(rule: SchoolRule, day: date) -> bool:
    if effective_status(rule) is not RuleStatus.ACTIVE:
        return False
    if loose := _loose_dates(rule):
        return day in loose
    if (rule.starts_on and day < rule.starts_on) or (rule.ends_on and day > rule.ends_on):
        return False
    return _matches_repetition(rule, day)


def _matches_repetition(rule: SchoolRule, day: date) -> bool:
    if rule.weekdays and day.weekday() not in rule.weekdays:
        return False
    # Every second week counts from the anchor's own week, never from today (F4-R45).
    return rule.repeat_weeks == 1 or alternation_week(day, rule.repeat_anchor) == 1


def state_on(rule: SchoolRule, today: date) -> RuleState:
    loose = _loose_dates(rule)
    first, last = (min(loose), max(loose)) if loose else (rule.starts_on, rule.ends_on)
    if first and today < first:
        return RuleState.NOT_STARTED
    if last and today > last:
        return RuleState.ENDED
    return RuleState.IN_FORCE


# ------------------------------------------------------------------ validation

RULE_ERROR_MESSAGES = {
    "KIND_NOT_SUPPORTED": "Este tipo de regra ainda não está disponível.",
    "STRENGTH_NOT_ALLOWED": "Este tipo de regra é sempre obrigatório.",
    "DATE_RANGE_INVALID": "A data de fim não pode ser anterior à data de início.",
    "TIME_RANGE_INVALID": "Indique a hora de início e de fim, por esta ordem.",
    "REPEAT_INVALID": "A repetição é semanal ou de 15 em 15 dias, com uma data de referência.",
    "WEEKDAY_INVALID": "Dia da semana inválido.",
    "NEVER_IN_FORCE": (
        "A regra nunca se aplica: nenhum dia do período coincide com os dias da semana "
        "ou com a quinzena."
    ),
    "DATES_EXCLUSIVE": "Com datas soltas não há período, dias da semana nem quinzena.",
    "WHEN_NOT_ALLOWED": "Este tipo de regra não aceita esse quando.",
    "TARGET_REPEATED": "O mesmo destinatário aparece duas vezes.",
    "TARGET_REQUIRED": "Falta indicar a quem se aplica a regra.",
    "TARGET_NOT_ALLOWED": "Este tipo de regra não aceita esse destinatário.",
    "TARGET_TOO_MANY": "Há destinatários a mais para este tipo de regra.",
    "PARAM_NOT_ALLOWED": "A regra tem um valor que este tipo não usa.",
    "PARAM_INVALID": "Um valor da regra falta ou é inválido.",
}


class SchoolRuleError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(RULE_ERROR_MESSAGES[code])
        self.code = code


def _require(condition: object, code: str) -> None:
    if not condition:
        raise SchoolRuleError(code)


def _require_when_fields(rule: SchoolRule) -> None:
    _require(
        not (rule.starts_on and rule.ends_on) or rule.ends_on >= rule.starts_on,
        "DATE_RANGE_INVALID",
    )
    # Lesson times are local clock times: one with a time zone cannot be compared.
    _require(
        (rule.start_time is None and rule.end_time is None)
        or (
            rule.start_time
            and rule.end_time
            and not (rule.start_time.tzinfo or rule.end_time.tzinfo)
            and rule.start_time < rule.end_time
        ),
        "TIME_RANGE_INVALID",
    )
    _require(
        rule.repeat_weeks == 1 or (rule.repeat_weeks == 2 and rule.repeat_anchor),
        "REPEAT_INVALID",
    )
    _require(set(rule.weekdays) <= set(range(7)), "WEEKDAY_INVALID")
    _require(
        not rule.dates
        or not (rule.starts_on or rule.ends_on or rule.weekdays or rule.repeat_weeks != 1),
        "DATES_EXCLUSIVE",
    )
    _require(_has_a_day_in_force(rule), "NEVER_IN_FORCE")


def _has_a_day_in_force(rule: SchoolRule) -> bool:
    """Only a closed period can be empty of matching days; stops at the first one."""
    if not (rule.starts_on and rule.ends_on):
        return True
    span = (rule.ends_on - rule.starts_on).days + 1
    days = (rule.starts_on + timedelta(days=offset) for offset in range(span))
    return any(_matches_repetition(rule, day) for day in days)


def _check_unavailable(rule: SchoolRule) -> None:
    teachers = rule.ids(TargetKind.TEACHER)
    _require(teachers or rule.ids(TargetKind.CLASS), "TARGET_REQUIRED")
    # "Except these classes" only narrows a rule about teachers.
    _require(teachers or not rule.ids(TargetKind.CLASS, TargetRole.EXCEPT), "TARGET_NOT_ALLOWED")


def _check_no_lessons(rule: SchoolRule) -> None:
    if not rule.ids(TargetKind.MODULE):
        return
    _require(len(rule.ids(TargetKind.SUBJECT)) == 1, "TARGET_TOO_MANY")
    _require(not rule.start_time, "WHEN_NOT_ALLOWED")


def _check_subject_window(rule: SchoolRule) -> None:
    _require(rule.start_time is not None and rule.end_time is not None, "TIME_RANGE_INVALID")
    _require(not rule.dates and rule.repeat_weeks == 1, "WHEN_NOT_ALLOWED")


def _check_max_simultaneous(rule: SchoolRule) -> None:
    maximum = rule.params.get("max_teachers")
    _require(type(maximum) is int and 1 <= maximum <= 50, "PARAM_INVALID")
    _require(not rule.start_time, "WHEN_NOT_ALLOWED")


def _iso_date(value: object) -> date | None:
    """The canonical YYYY-MM-DD text only, read by the same parser vigency uses."""
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.isoformat() == value else None


def _check_balance_classes(rule: SchoolRule) -> None:
    difference = rule.params.get("max_difference_minutes")
    _require(type(difference) is int and 0 <= difference <= 2400, "PARAM_INVALID")
    _require(not rule.start_time, "WHEN_NOT_ALLOWED")


def _check_priority_classes(rule: SchoolRule) -> None:
    _require(not rule.start_time, "WHEN_NOT_ALLOWED")


def _check_fixed_lesson(rule: SchoolRule) -> None:
    _require(rule.start_time is not None and rule.end_time is not None, "TIME_RANGE_INVALID")
    lessons = rule.params.get("lessons")
    _require(lessons is None or (type(lessons) is int and 1 <= lessons <= 12), "PARAM_INVALID")
    # An activity in a place takes all its hours, so it names no number of lessons.
    _require(lessons is None or not rule.ids(TargetKind.BUILDING), "PARAM_INVALID")


def _check_swap_day(rule: SchoolRule) -> None:
    from_date, to_date = (_iso_date(rule.params.get(key)) for key in ("from_date", "to_date"))
    _require(from_date and to_date and from_date != to_date, "PARAM_INVALID")
    _require(
        not (
            rule.starts_on
            or rule.ends_on
            or rule.weekdays
            or rule.dates
            or rule.repeat_weeks != 1
            or rule.repeat_anchor
            or rule.start_time
        ),
        "WHEN_NOT_ALLOWED",
    )


def _check_teacher_hours(rule: SchoolRule) -> None:
    limits = [rule.params.get(key) for key in ("min_minutes", "max_minutes")]
    given = [value for value in limits if value is not None]
    # bool is an int in Python: exclude it on purpose.
    _require(given and all(type(value) is int and value > 0 for value in given), "PARAM_INVALID")
    _require(len(given) < 2 or given[0] <= given[1], "PARAM_INVALID")
    _require(type(rule.params.get("proportional", False)) is bool, "PARAM_INVALID")
    # The limit is per week: a time of day would be silently ignored.
    _require(not rule.start_time, "WHEN_NOT_ALLOWED")


def proportional_minutes(
    value: int, *, school_days: int, week_days: int, lesson_minutes: int
) -> int:
    """The value of a week with ``school_days`` of the rule's ``week_days`` (W13).

    A full week keeps the value; a shorter one gets its share, rounded half up to a
    whole lesson. S12 shows the same figure before generating.
    """
    if school_days >= week_days:
        return value
    unit = 2 * week_days * lesson_minutes
    return lesson_minutes * ((2 * value * school_days + week_days * lesson_minutes) // unit)


def _check_teacher_days(rule: SchoolRule) -> None:
    days = rule.params.get("max_days")
    _require(type(days) is int and 1 <= days <= 5, "PARAM_INVALID")
    _require(not rule.start_time, "WHEN_NOT_ALLOWED")


def _check_role_margin(rule: SchoolRule) -> None:
    margin = rule.params.get("margin_percent")
    _require(type(margin) is int and 0 <= margin <= 100, "PARAM_INVALID")
    _require(not rule.start_time, "WHEN_NOT_ALLOWED")


_BLOCK_PARAMS = ("block_min", "block_max", "block_day_max")


def _check_block_exception(rule: SchoolRule) -> None:
    _require(rule.ids(TargetKind.TEACHER) or rule.ids(TargetKind.CLASS), "TARGET_REQUIRED")
    given = [rule.params[key] for key in _BLOCK_PARAMS if rule.params.get(key) is not None]
    both_shifts = rule.params.get("block_single_shift")
    _require(given or both_shifts is not None, "PARAM_INVALID")
    _require(all(type(value) is int and 1 <= value <= 12 for value in given), "PARAM_INVALID")
    _require(given == sorted(given), "PARAM_INVALID")
    # An exception only relaxes the shift rule; it never adds one.
    _require(both_shifts is None or both_shifts is False, "PARAM_INVALID")
    _require(not rule.start_time, "WHEN_NOT_ALLOWED")


def _has_room_audience(rule: SchoolRule) -> bool:
    return bool(
        rule.ids(TargetKind.TEACHER)
        or rule.ids(TargetKind.SUBJECT)
        or rule.ids(TargetKind.CLASS)
        or rule.ids(TargetKind.COURSE)
    )


def _check_room_common(rule: SchoolRule) -> None:
    _require(type(rule.params.get("technological_only", False)) is bool, "PARAM_INVALID")
    _require(not rule.start_time, "WHEN_NOT_ALLOWED")


def _check_room_audience(rule: SchoolRule) -> None:
    _require(_has_room_audience(rule), "TARGET_REQUIRED")
    _check_room_common(rule)


def _check_room_preferred(rule: SchoolRule) -> None:
    _check_room_audience(rule)
    order = rule.params.get("room_order")
    valid = (
        isinstance(order, (list, tuple))
        and bool(order)
        and all(type(row) is int and row > 0 for row in order)
        and len(set(order)) == len(order)
        and set(order) == set(rule.ids(TargetKind.ROOM))
    )
    _require(valid, "PARAM_INVALID")


def _check_room_forbidden(rule: SchoolRule) -> None:
    _require(
        not rule.ids(TargetKind.CLASS, TargetRole.EXCEPT) or _has_room_audience(rule),
        "TARGET_NOT_ALLOWED",
    )
    _check_room_common(rule)


def _check_room_exception(rule: SchoolRule) -> None:
    _require(_has_room_audience(rule), "TARGET_REQUIRED")
    flags = {
        key: rule.params[key] for key in ("other_rooms", "without_computers") if key in rule.params
    }
    _require(
        all(type(value) is bool for value in flags.values()) and any(flags.values()),
        "PARAM_INVALID",
    )
    _require(not rule.start_time, "WHEN_NOT_ALLOWED")


@dataclass(frozen=True)
class _KindSpec:
    """``targets`` maps each accepted (kind, role) to its (minimum, maximum)."""

    targets: Mapping[tuple[TargetKind, TargetRole], tuple[int, int | None]]
    check: Callable[[SchoolRule], None] = lambda rule: None
    params: frozenset[str] = frozenset()
    strengths: frozenset[RuleStrength] = frozenset({RuleStrength.HARD})


_ANY = (0, None)
_AT_LEAST_ONE = (1, None)
_INCLUDE, _EXCEPT = TargetRole.INCLUDE, TargetRole.EXCEPT
_ROOM_AUDIENCE = {
    (TargetKind.TEACHER, _INCLUDE): _ANY,
    (TargetKind.SUBJECT, _INCLUDE): _ANY,
    (TargetKind.CLASS, _INCLUDE): _ANY,
    (TargetKind.CLASS, _EXCEPT): _ANY,
    (TargetKind.COURSE, _INCLUDE): _ANY,
}
_ROOM_EXCEPTION_AUDIENCE = {
    key: value for key, value in _ROOM_AUDIENCE.items() if key[0] is not TargetKind.COURSE
}
_ROOM_TARGETS = {(TargetKind.ROOM, _INCLUDE): _AT_LEAST_ONE, **_ROOM_AUDIENCE}

# A new kind is one entry here: what it targets, which params and its own check.
_KIND_SPECS: dict[RuleKind, _KindSpec] = {
    RuleKind.UNAVAILABLE: _KindSpec(
        targets={
            (TargetKind.TEACHER, _INCLUDE): _ANY,
            (TargetKind.CLASS, _INCLUDE): _ANY,
            (TargetKind.CLASS, _EXCEPT): _ANY,
            (TargetKind.BUILDING, _INCLUDE): _ANY,
        },
        check=_check_unavailable,
    ),
    RuleKind.SWAP_DAY: _KindSpec(
        targets={
            (TargetKind.TEACHER, _INCLUDE): _AT_LEAST_ONE,
            (TargetKind.BUILDING, _INCLUDE): (0, 1),
        },
        check=_check_swap_day,
        params=frozenset({"from_date", "to_date"}),
    ),
    RuleKind.NO_LESSONS: _KindSpec(
        targets={
            (TargetKind.SUBJECT, _INCLUDE): _AT_LEAST_ONE,
            (TargetKind.MODULE, _INCLUDE): (0, 1),
            (TargetKind.CLASS, _INCLUDE): _ANY,
            (TargetKind.CLASS, _EXCEPT): _ANY,
            (TargetKind.TEACHER, _INCLUDE): _ANY,
            (TargetKind.BUILDING, _INCLUDE): _ANY,
        },
        check=_check_no_lessons,
    ),
    RuleKind.SUBJECT_WINDOW: _KindSpec(
        targets={
            (TargetKind.SUBJECT, _INCLUDE): _AT_LEAST_ONE,
            (TargetKind.CLASS, _INCLUDE): _ANY,
            (TargetKind.CLASS, _EXCEPT): _ANY,
            (TargetKind.BUILDING, _INCLUDE): _ANY,
        },
        check=_check_subject_window,
    ),
    RuleKind.MAX_SIMULTANEOUS: _KindSpec(
        targets={(TargetKind.SUBJECT, _INCLUDE): _AT_LEAST_ONE},
        check=_check_max_simultaneous,
        params=frozenset({"max_teachers"}),
    ),
    RuleKind.BALANCE_CLASSES: _KindSpec(
        targets={
            (TargetKind.TEACHER, _INCLUDE): (1, 1),
            (TargetKind.CLASS, _INCLUDE): (2, None),
        },
        check=_check_balance_classes,
        params=frozenset({"max_difference_minutes"}),
        strengths=frozenset({RuleStrength.PREFERENCE}),
    ),
    RuleKind.PRIORITY_CLASSES: _KindSpec(
        targets={
            (TargetKind.TEACHER, _INCLUDE): _AT_LEAST_ONE,
            (TargetKind.CLASS, _INCLUDE): _AT_LEAST_ONE,
        },
        check=_check_priority_classes,
        strengths=frozenset({RuleStrength.PREFERENCE}),
    ),
    RuleKind.BLOCK_EXCEPTION: _KindSpec(
        targets={
            (TargetKind.TEACHER, _INCLUDE): _ANY,
            (TargetKind.CLASS, _INCLUDE): _ANY,
            (TargetKind.SUBJECT, _INCLUDE): _ANY,
        },
        check=_check_block_exception,
        params=frozenset({*_BLOCK_PARAMS, "block_single_shift"}),
    ),
    RuleKind.TEACHER_HOURS: _KindSpec(
        targets={
            (TargetKind.TEACHER, _INCLUDE): (1, 1),
            (TargetKind.CLASS, _INCLUDE): _ANY,
        },
        check=_check_teacher_hours,
        params=frozenset({"min_minutes", "max_minutes", "proportional"}),
    ),
    RuleKind.TEACHER_DAYS: _KindSpec(
        targets={
            (TargetKind.TEACHER, _INCLUDE): _AT_LEAST_ONE,
            (TargetKind.CLASS, _INCLUDE): _ANY,
        },
        check=_check_teacher_days,
        params=frozenset({"max_days"}),
    ),
    RuleKind.ROLE_MARGIN: _KindSpec(
        targets={(TargetKind.TEACHER, _INCLUDE): _AT_LEAST_ONE},
        check=_check_role_margin,
        params=frozenset({"margin_percent"}),
    ),
    RuleKind.ROOM_REQUIRED: _KindSpec(
        targets=_ROOM_TARGETS,
        check=_check_room_audience,
        params=frozenset({"technological_only"}),
    ),
    RuleKind.ROOM_PREFERRED: _KindSpec(
        targets=_ROOM_TARGETS,
        check=_check_room_preferred,
        params=frozenset({"room_order", "technological_only"}),
        strengths=frozenset({RuleStrength.PREFERENCE}),
    ),
    RuleKind.ROOM_RESERVED: _KindSpec(
        targets=_ROOM_TARGETS,
        check=_check_room_audience,
        params=frozenset({"technological_only"}),
    ),
    RuleKind.ROOM_FORBIDDEN: _KindSpec(
        targets=_ROOM_TARGETS,
        check=_check_room_forbidden,
        params=frozenset({"technological_only"}),
    ),
    RuleKind.ROOM_EXCEPTION: _KindSpec(
        targets=_ROOM_EXCEPTION_AUDIENCE,
        check=_check_room_exception,
        params=frozenset({"other_rooms", "without_computers"}),
    ),
    RuleKind.FIXED_LESSON: _KindSpec(
        targets={
            (TargetKind.TEACHER, _INCLUDE): (1, 1),
            (TargetKind.CLASS, _INCLUDE): (1, 1),
            (TargetKind.SUBJECT, _INCLUDE): (0, 1),
            (TargetKind.BUILDING, _INCLUDE): (0, 1),
        },
        check=_check_fixed_lesson,
        params=frozenset({"lessons"}),
    ),
}


def _require_targets(rule: SchoolRule, spec: _KindSpec) -> None:
    keys = [(target.kind, target.role) for target in rule.targets]
    identities = {(target.kind, target.id) for target in rule.targets}
    _require(len(identities) == len(rule.targets), "TARGET_REPEATED")
    _require(set(keys) <= set(spec.targets), "TARGET_NOT_ALLOWED")
    for key, (minimum, maximum) in spec.targets.items():
        _require(keys.count(key) >= minimum, "TARGET_REQUIRED")
        _require(maximum is None or keys.count(key) <= maximum, "TARGET_TOO_MANY")


def validate_rule(rule: SchoolRule) -> None:
    """Raise ``SchoolRuleError`` for the first problem of one rule."""
    spec = _KIND_SPECS.get(rule.kind)
    _require(spec, "KIND_NOT_SUPPORTED")
    _require(rule.strength in spec.strengths, "STRENGTH_NOT_ALLOWED")
    _require_when_fields(rule)
    _require_targets(rule, spec)
    _require(set(rule.params) <= spec.params, "PARAM_NOT_ALLOWED")
    spec.check(rule)


def reached_classes(rule: SchoolRule, class_ids: Iterable[int]) -> list[int]:
    included = rule.ids(TargetKind.CLASS)
    excepted = rule.ids(TargetKind.CLASS, TargetRole.EXCEPT)
    return [
        class_id
        for class_id in class_ids
        if (not included or class_id in included) and class_id not in excepted
    ]


def window_covers(rule: SchoolRule, day: date) -> bool:
    """A subject window closes every day of its period, also off its weekdays."""
    if effective_status(rule) is not RuleStatus.ACTIVE:
        return False
    if rule.starts_on and day < rule.starts_on:
        return False
    return not (rule.ends_on and day > rule.ends_on)


def merged_hours(rules: Sequence[SchoolRule]) -> list[tuple[time, time]]:
    merged: list[tuple[time, time]] = []
    for start, end in sorted((rule.start_time, rule.end_time) for rule in rules):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


# ------------------------------------------------------------------ conflicts


def _minutes(start: time, end: time) -> int:
    return (end.hour - start.hour) * 60 + end.minute - start.minute


def _is_general_unavailability_of(rule: SchoolRule, teacher_id: int) -> bool:
    return (
        rule.kind is RuleKind.UNAVAILABLE
        and teacher_id in rule.ids(TargetKind.TEACHER)
        and not any(target.kind is TargetKind.CLASS for target in rule.targets)
    )


def _touches(rule: SchoolRule, building_id: int | None, start: time, end: time) -> bool:
    """Real clock time, half-open: 09:00-10:00 does not touch 10:00-11:00."""
    buildings = rule.ids(TargetKind.BUILDING)
    if buildings and building_id not in buildings:
        return False
    return rule.start_time is None or (rule.start_time < end and start < rule.end_time)


def _blockers(
    unavailabilities: Sequence[SchoolRule], day: date, building_id: int | None, interval
) -> list[SchoolRule]:
    return [
        rule
        for rule in unavailabilities
        if in_force_on(rule, day) and _touches(rule, building_id, *interval)
    ]


def _weekly_minimum_conflicts(
    hours: SchoolRule,
    unavailabilities: Sequence[SchoolRule],
    days: Sequence[TeachingDay],
    since: date,
) -> list[SchoolRule]:
    """Unavailabilities that leave some week of ``hours`` short of its minimum."""
    minimum = hours.params.get("min_minutes")
    if minimum is None:
        return []
    blocking: list[SchoolRule] = []
    for _, week in groupby(days, key=lambda item: item.day.isocalendar()[:2]):
        week = list(week)
        possible = free = 0
        week_blockers: list[SchoolRule] = []
        for teaching_day in (item for item in week if in_force_on(hours, item.day)):
            day_possible, day_free = [0], [0]
            for building_id, intervals in teaching_day.intervals.items():
                total = left = 0
                for interval in intervals:
                    found = _blockers(unavailabilities, teaching_day.day, building_id, interval)
                    # The past still counts in the week, but is nothing left to decide.
                    week_blockers += found if teaching_day.day >= since else []
                    total += _minutes(*interval)
                    left += 0 if found else _minutes(*interval)
                day_possible.append(total)
                day_free.append(left)
            possible += max(day_possible)
            free += max(day_free)
        # ponytail: exact fifths here; rounding to the period is the engine's job.
        share = len(week) if hours.params.get("proportional") else 5
        if free * 5 < minimum * share <= possible * 5:
            blocking += week_blockers
    return blocking


def _share_of_week(rule: SchoolRule, value: int, days: Sequence[date]) -> Fraction:
    """``value`` scaled to the days of one week, in exact fifths."""
    if not rule.params.get("proportional"):
        return Fraction(value)
    return Fraction(value * len(days), len(rule.weekdays) or 5)


def _minimum_above_maximum(low: SchoolRule, high: SchoolRule, days: Sequence[TeachingDay]) -> bool:
    """True when a week asks ``low`` for more lessons than ``high`` allows of the same ones."""
    minimum, maximum = low.params.get("min_minutes"), high.params.get("max_minutes")
    if minimum is None or maximum is None:
        return False
    if not low.ids(TargetKind.TEACHER) & high.ids(TargetKind.TEACHER):
        return False
    # The maximum must count every lesson the minimum counts.
    classes = high.ids(TargetKind.CLASS)
    if classes and not (low.ids(TargetKind.CLASS) and low.ids(TargetKind.CLASS) <= classes):
        return False
    for _, week in groupby(days, key=lambda item: item.day.isocalendar()[:2]):
        week = [item.day for item in week]
        asked = [day for day in week if in_force_on(low, day)]
        allowed = [day for day in week if in_force_on(high, day)]
        if (
            asked
            and set(asked) <= set(allowed)
            and _share_of_week(low, minimum, asked) > _share_of_week(high, maximum, allowed)
        ):
            return True
    return False


def _swap_target_conflicts(
    swap: SchoolRule,
    teacher_id: int,
    unavailabilities: Sequence[SchoolRule],
    days: Sequence[TeachingDay],
) -> list[SchoolRule]:
    """Unavailabilities that together leave nothing on the day the teacher moves to."""
    target = _loose_dates(swap)[1]
    buildings = swap.ids(TargetKind.BUILDING)
    found = [
        _blockers(unavailabilities, target, building_id, interval)
        for teaching_day in days
        if teaching_day.day == target and in_force_on(swap, target)
        for building_id, intervals in teaching_day.intervals.items()
        if not buildings or building_id in buildings
        for interval in intervals
    ]
    if not found or not all(found):
        return []
    return [rule for blockers in found for rule in blockers]


def _swaps_into_each_other(
    first: SchoolRule, second: SchoolRule, days: Sequence[TeachingDay]
) -> bool:
    """One swap moves a teacher to the day another swap takes away: both days are lost."""
    for moving, leaving in ((first, second), (second, first)):
        target = _loose_dates(moving)[1]
        if (
            target == _loose_dates(leaving)[0]
            and in_force_on(moving, target)
            and in_force_on(leaving, target)
            and any(teaching_day.day == target for teaching_day in days)
        ):
            return True
    return False


def _swap_chain_conflicts(
    swaps: Sequence[SchoolRule], days: Sequence[TeachingDay]
) -> list[tuple[SchoolRule, SchoolRule]]:
    return [
        (first, second)
        for first, second in combinations(swaps, 2)
        if first.ids(TargetKind.TEACHER) & second.ids(TargetKind.TEACHER)
        and _swaps_into_each_other(first, second, days)
    ]


BuildingOn = Callable[[int, date], int | None]


@dataclass(frozen=True)
class TaughtLesson:
    """A subject a teacher gives some classes together."""

    teacher_id: int
    subject_id: int
    class_ids: frozenset[int]


def _candidates(
    fixed: SchoolRule, class_id: int, taught: Sequence[TaughtLesson]
) -> list[tuple[int, frozenset[int]]]:
    """The (subject, classes) that could be the fixed lesson, as in the pins.

    With no known assignment: the subject the rule names, for its own class.
    """
    teachers, subjects = fixed.ids(TargetKind.TEACHER), fixed.ids(TargetKind.SUBJECT)
    found = [
        (row.subject_id, row.class_ids)
        for row in taught
        if row.teacher_id in teachers
        and class_id in row.class_ids
        and (not subjects or row.subject_id in subjects)
    ]
    return found or [(subject_id, frozenset({class_id})) for subject_id in subjects]


def _window_hours(
    windows: Sequence[SchoolRule],
    subject_id: int,
    class_ids: Iterable[int],
    day: date,
    building_on: BuildingOn | None,
) -> tuple[list[SchoolRule], list[tuple[time, time]]]:
    """The windows that limit this subject on this day, and the hours they leave open.

    As in the translation, a window of a building reaches the classes on the days one
    of them is there, wherever the lesson is. Without ``building_on`` such a window may
    open hours but is never reported.
    """
    covering = []
    for rule in windows:
        reached = reached_classes(rule, class_ids)
        buildings = rule.ids(TargetKind.BUILDING)
        if (
            subject_id in rule.ids(TargetKind.SUBJECT)
            and reached
            and window_covers(rule, day)
            and (
                building_on is None
                or not buildings
                or any(building_on(class_id, day) in buildings for class_id in reached)
            )
        ):
            covering.append(rule)
    causes = [rule for rule in covering if building_on or not rule.ids(TargetKind.BUILDING)]
    return causes, merged_hours([rule for rule in covering if in_force_on(rule, day)])


def _falls_short(
    fixed: SchoolRule,
    grids: Iterable[Sequence[tuple[time, time]]],
    allowed: Sequence[tuple[time, time]],
) -> bool:
    """True when every grid with slots in the fixed hours has too few of them open."""
    short = []
    for intervals in grids:
        slots = [
            (start, end)
            for start, end in intervals
            if fixed.start_time <= start and end <= fixed.end_time
        ]
        left = sum(any(a <= start and end <= b for a, b in allowed) for start, end in slots)
        if slots:
            short.append(left < (fixed.params.get("lessons") or len(slots)))
    return bool(short) and all(short)


def _windows_closing(
    fixed: SchoolRule,
    windows: Sequence[SchoolRule],
    days: Sequence[TeachingDay],
    building_on: BuildingOn | None,
    taught: Sequence[TaughtLesson],
) -> list[SchoolRule]:
    """Subject windows that leave a fixed lesson too few slots on some day.

    A slot is lost only when the windows close it to every subject that could take it.
    """
    # A rule that lost its class (or any target) is not applied, so nothing closes it.
    if effective_status(fixed) is not RuleStatus.ACTIVE:
        return []
    (class_id,) = fixed.ids(TargetKind.CLASS)
    candidates = _candidates(fixed, class_id, taught)
    closing: list[SchoolRule] = []
    for teaching_day in (item for item in days if in_force_on(fixed, item.day)):
        day = teaching_day.day
        hours = [_window_hours(windows, *row, day, building_on) for row in candidates]
        # One subject that no window limits can take any slot.
        if not hours or not all(causes for causes, _ in hours):
            continue
        home = building_on(class_id, day) if building_on else None
        # The grid of the place, else of the class; if neither is known, every grid.
        keys = (*fixed.ids(TargetKind.BUILDING), home) if building_on else ()
        known = [teaching_day.intervals[key] for key in keys if key in teaching_day.intervals]
        grids = known[:1] or teaching_day.intervals.values()
        if _falls_short(fixed, grids, [span for _, allowed in hours for span in allowed]):
            closing += [rule for causes, _ in hours for rule in causes]
    return closing


def rule_conflicts(
    rules: Sequence[SchoolRule],
    days: Sequence[TeachingDay],
    *,
    since: date = date.min,
    building_on: BuildingOn | None = None,
    taught: Sequence[TaughtLesson] = (),
) -> tuple[tuple[SchoolRule, SchoolRule], ...]:
    """Pairs of hard rules that cannot both be met on these teaching days.

    ``days`` are whole weeks; a pair that only blocks days before ``since`` is left out.
    """
    days = sorted(days, key=lambda item: item.day)
    upcoming = [item for item in days if item.day >= since]
    hard = [rule for rule in rules if rule.strength is RuleStrength.HARD]
    pairs: dict[tuple[int, int], tuple[SchoolRule, SchoolRule]] = {}
    for rule in hard:
        if rule.kind not in (RuleKind.TEACHER_HOURS, RuleKind.SWAP_DAY):
            continue
        for teacher_id in sorted(rule.ids(TargetKind.TEACHER)):
            unavailabilities = [
                other for other in hard if _is_general_unavailability_of(other, teacher_id)
            ]
            if rule.kind is RuleKind.TEACHER_HOURS:
                blocking = _weekly_minimum_conflicts(rule, unavailabilities, days, since)
            else:
                blocking = _swap_target_conflicts(rule, teacher_id, unavailabilities, upcoming)
            # Keyed by identity: each pair appears once, in the order first seen.
            for other in blocking:
                pairs.setdefault((id(rule), id(other)), (rule, other))
    limits = [rule for rule in hard if rule.kind is RuleKind.TEACHER_HOURS]
    for low in limits:
        for high in limits:
            if low is not high and _minimum_above_maximum(low, high, upcoming):
                pairs.setdefault((id(low), id(high)), (low, high))
    swaps = [rule for rule in hard if rule.kind is RuleKind.SWAP_DAY]
    for first, second in _swap_chain_conflicts(swaps, upcoming):
        pairs.setdefault((id(first), id(second)), (first, second))
    windows = [rule for rule in hard if rule.kind is RuleKind.SUBJECT_WINDOW]
    for fixed in (rule for rule in hard if rule.kind is RuleKind.FIXED_LESSON):
        for window in _windows_closing(fixed, windows, upcoming, building_on, taught):
            pairs.setdefault((id(fixed), id(window)), (fixed, window))
    return tuple(pairs.values())


# ------------------------------------------------------------------ sentence

_WEEKDAY_NAMES = ("segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo")


def _join(items: Sequence[str]) -> str:
    return " e ".join(filter(None, (", ".join(items[:-1]), items[-1]))) if items else ""


def _day_text(day: date) -> str:
    return day.strftime("%d/%m/%Y")


def _names(
    rule: SchoolRule,
    names: Mapping[tuple[TargetKind, int], str],
    kind: TargetKind,
    role: TargetRole = TargetRole.INCLUDE,
) -> list[str]:
    return [names[(t.kind, t.id)] for t in rule.targets if (t.kind, t.role) == (kind, role)]


def _plural(items: Sequence[str], one: str, many: str) -> str:
    return f"{many if len(items) > 1 else one} {_join(items)}"


def _class_scope(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    included = _names(rule, names, TargetKind.CLASS)
    excepted = _names(rule, names, TargetKind.CLASS, TargetRole.EXCEPT)
    text = f" {_plural(included, 'na turma', 'nas turmas')}" if included else ""
    if excepted:
        text += f"{'' if included else ' em todas as turmas'} exceto {_join(excepted)}"
    return text


def _weekdays_text(weekdays: Sequence[int]) -> str:
    """Portuguese: Monday to Friday are feminine ("-feiras"), the weekend is masculine."""
    days = sorted(set(weekdays))
    working = [_WEEKDAY_NAMES[day] + "s" for day in days if day < 5]
    parts = [f"às {_join(working)}-feiras"] if working else []
    parts += [f"aos {_WEEKDAY_NAMES[day]}s" for day in days if day >= 5]
    return _join(parts)


def _when_parts(rule: SchoolRule) -> list[str]:
    parts = []
    if rule.dates:
        days = [_day_text(day) for day in sorted(rule.dates)]
        parts.append(_plural(days, "no dia", "nos dias"))
    if rule.starts_on and rule.ends_on:
        parts.append(f"de {_day_text(rule.starts_on)} a {_day_text(rule.ends_on)}")
    elif rule.starts_on:
        parts.append(f"a partir de {_day_text(rule.starts_on)}")
    elif rule.ends_on:
        parts.append(f"até {_day_text(rule.ends_on)}")
    if rule.weekdays:
        parts.append(_weekdays_text(rule.weekdays))
    if rule.repeat_weeks == 2:
        parts.append(f"de 15 em 15 dias a contar de {_day_text(rule.repeat_anchor)}")
    return parts


def _time_part(rule: SchoolRule) -> list[str]:
    if rule.start_time is None:
        return []
    return [f"das {rule.start_time:%H:%M} às {rule.end_time:%H:%M}"]


def _building_part(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> list[str]:
    buildings = _names(rule, names, TargetKind.BUILDING)
    return [_plural(buildings, "no edifício", "nos edifícios")] if buildings else []


def _duration_text(minutes: int) -> str:
    hours, rest = divmod(minutes, 60)
    parts = [f"{hours} hora{'s' if hours > 1 else ''}"] if hours else []
    parts += [f"{rest} minuto{'s' if rest > 1 else ''}"] if rest else []
    return _join(parts)


def _when_text(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    when = _when_parts(rule) or ["em todos os dias"]
    return ", ".join(when + _time_part(rule) + _building_part(rule, names))


def _unavailable_sentence(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    teachers = _names(rule, names, TargetKind.TEACHER)
    classes = _names(rule, names, TargetKind.CLASS)
    if teachers:
        who, plural, scope = _join(teachers), len(teachers) > 1, _class_scope(rule, names)
    else:
        who = _plural(classes, "A turma", "As turmas")
        plural, scope = len(classes) > 1, ""
    verb = "não estão disponíveis" if plural else "não está disponível"
    return f"{who} {verb}{scope} {_when_text(rule, names)}"


def _no_lessons_sentence(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    subjects = _join(_names(rule, names, TargetKind.SUBJECT))
    modules = _names(rule, names, TargetKind.MODULE)
    module = f", módulo {_join(modules)}" if modules else ""
    teachers = _names(rule, names, TargetKind.TEACHER)
    teacher = f" com {_join(teachers)}" if teachers else ""
    scope = _class_scope(rule, names)
    return f"Não há aulas de {subjects}{module}{teacher}{scope} {_when_text(rule, names)}"


def _subject_window_sentence(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    subjects = _join(_names(rule, names, TargetKind.SUBJECT))
    when = ", ".join([*_time_part(rule), *_when_parts(rule), *_building_part(rule, names)])
    return f"Só há aulas de {subjects}{_class_scope(rule, names)} {when}"


def _max_simultaneous_sentence(
    rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]
) -> str:
    subjects = _join(_names(rule, names, TargetKind.SUBJECT))
    maximum = rule.params["max_teachers"]
    noun = "professor" if maximum == 1 else "professores"
    verb = "dá" if maximum == 1 else "dão"
    return (
        f"No máximo {maximum} {noun} de {subjects} {verb} aulas ao mesmo tempo "
        f"{_when_text(rule, names)}"
    )


def _swap_day_sentence(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    teachers = _names(rule, names, TargetKind.TEACHER)
    source, target = (_day_text(day) for day in _loose_dates(rule))
    verb = "trocam" if len(teachers) > 1 else "troca"
    swap = f"{_join(teachers)} {verb} o dia {source} pelo dia {target}"
    return ", ".join([swap, *_building_part(rule, names)])


def _teacher_hours_sentence(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    teacher = _join(_names(rule, names, TargetKind.TEACHER))
    minimum, maximum = (rule.params.get(key) for key in ("min_minutes", "max_minutes"))
    if minimum == maximum:
        limits = [f"exatamente {_duration_text(minimum)}"]
    else:
        limits = [f"no mínimo {_duration_text(minimum)}"] if minimum else []
        limits += [f"no máximo {_duration_text(maximum)}"] if maximum else []
    when = ", ".join(_when_parts(rule) + _building_part(rule, names))
    sentence = f"{teacher} tem {_join(limits)} por semana{_class_scope(rule, names)}"
    sentence += f" {when}" if when else ""
    if rule.params.get("proportional"):
        sentence += ", proporcional nas semanas incompletas"
    return sentence


def _teacher_days_sentence(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    teachers = _names(rule, names, TargetKind.TEACHER)
    days = rule.params["max_days"]
    verb = "dão aulas cada um" if len(teachers) > 1 else "dá aulas"
    sentence = f"{_join(teachers)} {verb} no máximo em {days} dia{'s' if days > 1 else ''}"
    sentence += f" por semana{_class_scope(rule, names)}"
    when = ", ".join(_when_parts(rule))
    return f"{sentence} {when}" if when else sentence


def _balance_classes_sentence(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    teacher = _join(_names(rule, names, TargetKind.TEACHER))
    classes = _plural(_names(rule, names, TargetKind.CLASS), "a turma", "as turmas")
    difference = rule.params["max_difference_minutes"]
    most = (
        f"no máximo {_duration_text(difference)} de diferença"
        if difference
        else "sem diferença de horas"
    )
    sentence = f"{teacher} reparte as horas entre {classes}: {most} por semana"
    when = ", ".join(_when_parts(rule))
    return f"{sentence} {when}" if when else sentence


def _priority_classes_sentence(
    rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]
) -> str:
    teachers = _names(rule, names, TargetKind.TEACHER)
    classes = _names(rule, names, TargetKind.CLASS)
    verb = "dão" if len(teachers) > 1 else "dá"
    target = _plural(classes, "à turma", "às turmas")
    sentence = f"{_join(teachers)} {verb} prioridade {target}"
    when = ", ".join(_when_parts(rule))
    return f"{sentence} {when}" if when else sentence


def _role_margin_sentence(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    teachers = _join(_names(rule, names, TargetKind.TEACHER))
    margin = rule.params["margin_percent"]
    return (
        f"A margem dos cargos não protegidos de {teachers} é de {margin}% {_when_text(rule, names)}"
    )


def _block_exception_sentence(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    teachers = _names(rule, names, TargetKind.TEACHER)
    subjects = _names(rule, names, TargetKind.SUBJECT)
    who = f" de {_join(teachers)}" if teachers else ""
    what = f" a {_join(subjects)}" if subjects else ""
    values = [
        f"{label} {rule.params[key]}"
        for key, label in zip(
            _BLOCK_PARAMS,
            ("bloco mínimo de", "bloco máximo de", "máximo por dia de"),
            strict=True,
        )
        if rule.params.get(key) is not None
    ]
    if rule.params.get("block_single_shift") is False:
        values.append("pode usar os dois turnos")
    scope = _class_scope(rule, names)
    return f"Exceção de blocos{who}{what}{scope}: {', '.join(values)} {_when_text(rule, names)}"


def _room_audience_text(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    subjects = _names(rule, names, TargetKind.SUBJECT)
    teachers = _names(rule, names, TargetKind.TEACHER)
    courses = _names(rule, names, TargetKind.COURSE)
    parts = []
    if subjects:
        parts.append(f"de {_join(subjects)}")
    if teachers:
        parts.append(f"com {_join(teachers)}")
    scope = _class_scope(rule, names).strip()
    if scope:
        parts.append(scope)
    if courses:
        parts.append(_plural(courses, "do curso", "dos cursos"))
    return " ".join(parts)


def _room_tech_text(rule: SchoolRule) -> str:
    return " (só disciplinas tecnológicas)" if rule.params.get("technological_only") else ""


def _room_required_sentence(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    audience = _room_audience_text(rule, names)
    rooms = _plural(_names(rule, names, TargetKind.ROOM), "na sala", "nas salas")
    lead = f"As aulas {audience}" if audience else "As aulas"
    return f"{lead} são só {rooms}{_room_tech_text(rule)} {_when_text(rule, names)}"


def _room_preferred_sentence(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    audience = _room_audience_text(rule, names)
    ordered = [
        names[(TargetKind.ROOM, room_id)]
        for room_id in rule.params.get("room_order", ())
        if (TargetKind.ROOM, room_id) in names
    ] or _names(rule, names, TargetKind.ROOM)
    rooms = _plural(ordered, "a sala", "as salas")
    lead = f"As aulas {audience}" if audience else "As aulas"
    return f"{lead} preferem {rooms}{_room_tech_text(rule)} {_when_text(rule, names)}"


def _room_reserved_sentence(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    audience = _room_audience_text(rule, names)
    rooms = _names(rule, names, TargetKind.ROOM)
    verb = "estão reservadas" if len(rooms) > 1 else "está reservada"
    lead = _plural(rooms, "A sala", "As salas")
    target = f" para as aulas {audience}" if audience else ""
    return f"{lead} {verb}{target}{_room_tech_text(rule)} {_when_text(rule, names)}"


def _room_forbidden_sentence(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    audience = _room_audience_text(rule, names)
    rooms = _plural(_names(rule, names, TargetKind.ROOM), "a sala", "as salas")
    lead = f"As aulas {audience} não podem usar" if audience else "Ninguém pode usar"
    return f"{lead} {rooms}{_room_tech_text(rule)} {_when_text(rule, names)}"


def _room_exception_sentence(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    audience = _room_audience_text(rule, names)
    values = []
    if rule.params.get("other_rooms") is True:
        values.append("as salas obrigatórias passam a preferidas")
    if rule.params.get("without_computers") is True:
        values.append("não são precisos computadores")
    lead = f"Exceção de sala {audience}" if audience else "Exceção de sala"
    return f"{lead}: {', '.join(values)} {_when_text(rule, names)}"


def _fixed_lesson_sentence(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    teacher = _join(_names(rule, names, TargetKind.TEACHER))
    subject = _join(_names(rule, names, TargetKind.SUBJECT)) or "aula"
    group = _join(_names(rule, names, TargetKind.CLASS))
    place = "".join(f" em {name}" for name in _names(rule, names, TargetKind.BUILDING))
    lessons = rule.params.get("lessons")
    hours = (
        [
            f"{lessons} tempo{'s' if lessons > 1 else ''} entre as {rule.start_time:%H:%M} "
            f"e as {rule.end_time:%H:%M}"
        ]
        if lessons
        else _time_part(rule)
    )
    when = ", ".join([*(_when_parts(rule) or ["em todos os dias"]), *hours])
    return f"A turma {group} tem {subject} com {teacher}{place} {when}"


_SENTENCES: dict[RuleKind, Callable[[SchoolRule, Mapping[tuple[TargetKind, int], str]], str]] = {
    RuleKind.UNAVAILABLE: _unavailable_sentence,
    RuleKind.SWAP_DAY: _swap_day_sentence,
    RuleKind.NO_LESSONS: _no_lessons_sentence,
    RuleKind.SUBJECT_WINDOW: _subject_window_sentence,
    RuleKind.MAX_SIMULTANEOUS: _max_simultaneous_sentence,
    RuleKind.TEACHER_HOURS: _teacher_hours_sentence,
    RuleKind.TEACHER_DAYS: _teacher_days_sentence,
    RuleKind.ROLE_MARGIN: _role_margin_sentence,
    RuleKind.BALANCE_CLASSES: _balance_classes_sentence,
    RuleKind.PRIORITY_CLASSES: _priority_classes_sentence,
    RuleKind.BLOCK_EXCEPTION: _block_exception_sentence,
    RuleKind.ROOM_REQUIRED: _room_required_sentence,
    RuleKind.ROOM_PREFERRED: _room_preferred_sentence,
    RuleKind.ROOM_RESERVED: _room_reserved_sentence,
    RuleKind.ROOM_FORBIDDEN: _room_forbidden_sentence,
    RuleKind.ROOM_EXCEPTION: _room_exception_sentence,
    RuleKind.FIXED_LESSON: _fixed_lesson_sentence,
}


_KIND_LABELS = {
    RuleKind.UNAVAILABLE: "não disponível",
    RuleKind.SWAP_DAY: "troca de dia",
    RuleKind.NO_LESSONS: "sem aulas",
    RuleKind.SUBJECT_WINDOW: "horas da disciplina",
    RuleKind.MAX_SIMULTANEOUS: "máximo em simultâneo",
    RuleKind.TEACHER_HOURS: "horas por semana",
    RuleKind.TEACHER_DAYS: "dias por semana",
    RuleKind.ROLE_MARGIN: "margem dos cargos",
    RuleKind.BALANCE_CLASSES: "equilíbrio entre turmas",
    RuleKind.PRIORITY_CLASSES: "prioridade entre turmas",
    RuleKind.BLOCK_EXCEPTION: "exceção de blocos",
    RuleKind.ROOM_REQUIRED: "sala obrigatória",
    RuleKind.ROOM_PREFERRED: "sala preferida",
    RuleKind.ROOM_RESERVED: "sala reservada",
    RuleKind.ROOM_FORBIDDEN: "sala interdita",
    RuleKind.ROOM_EXCEPTION: "exceção de sala",
    RuleKind.FIXED_LESSON: "aula em hora marcada",
}
_TARGET_NOUNS = {
    TargetKind.TEACHER: ("o professor", "os professores"),
    TargetKind.CLASS: ("a turma", "as turmas"),
    TargetKind.SUBJECT: ("a disciplina", "as disciplinas"),
    TargetKind.MODULE: ("o módulo", "os módulos"),
    TargetKind.COURSE: ("o curso", "os cursos"),
    TargetKind.ROOM: ("a sala", "as salas"),
}


def _incomplete_sentence(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    """A rule that lost a target never reads as a statement about what is left."""
    remaining = []
    for role, prefix in ((TargetRole.INCLUDE, ""), (TargetRole.EXCEPT, "exceto ")):
        for kind, (one, many) in _TARGET_NOUNS.items():
            if found := _names(rule, names, kind, role):
                remaining.append(prefix + _plural(found, one, many))
    places = _names(rule, names, TargetKind.BUILDING)
    if rule.kind is RuleKind.FIXED_LESSON and places:
        remaining.append(_plural(places, "o edifício", "os edifícios"))
    who = f"Resta: {', '.join(remaining)}" if remaining else "Não resta nenhum"
    if rule.kind is RuleKind.SWAP_DAY:
        source, target = (_day_text(day) for day in _loose_dates(rule))
        swap = f"o dia {source} pelo dia {target}"
        when = ", ".join([swap, *_building_part(rule, names)])
    else:
        when = _when_text(rule, names)
    lost = rule.target_count - len(rule.targets)
    gone = "se apagou um" if lost == 1 else f"se apagaram {lost}"
    return (
        f"Regra «{_KIND_LABELS[rule.kind]}» incompleta, porque {gone} dos elementos a que se "
        f"aplicava. {who}; {when}. Confirme a quem se aplica"
    )


def rule_sentence(rule: SchoolRule, names: Mapping[tuple[TargetKind, int], str]) -> str:
    """The rule as the school reads it (F4-D17). ``names`` covers every stored target."""
    _require(rule.kind in _SENTENCES, "KIND_NOT_SUPPORTED")
    if len(rule.targets) < rule.target_count:
        return _incomplete_sentence(rule, names)
    return _SENTENCES[rule.kind](rule, names)
