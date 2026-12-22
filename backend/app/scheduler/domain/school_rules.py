"""School rules with dates (F4-D18..D26, W01..W03): pure values and decisions.

A rule says who, what and when. ``in_force_on`` is the single answer to "does
this rule apply on this day"; ``validate_rule`` is the single answer to "is
this rule well formed". Weekdays follow ``date.weekday()`` (Monday is 0), as
timeslots and availability marks do.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, time, timedelta
from enum import StrEnum
from itertools import groupby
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

_MESSAGES = {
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
        super().__init__(_MESSAGES[code])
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


def _iso_date(value: object) -> date | None:
    """The canonical YYYY-MM-DD text only, read by the same parser vigency uses."""
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.isoformat() == value else None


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
            (TargetKind.CLASS, _INCLUDE): _ANY,
            (TargetKind.CLASS, _EXCEPT): _ANY,
            (TargetKind.TEACHER, _INCLUDE): _ANY,
            (TargetKind.BUILDING, _INCLUDE): _ANY,
        },
    ),
    RuleKind.TEACHER_HOURS: _KindSpec(
        targets={
            (TargetKind.TEACHER, _INCLUDE): (1, 1),
            (TargetKind.CLASS, _INCLUDE): _ANY,
        },
        check=_check_teacher_hours,
        params=frozenset({"min_minutes", "max_minutes", "proportional"}),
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
    hours: SchoolRule, unavailabilities: Sequence[SchoolRule], days: Sequence[TeachingDay]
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
                    week_blockers += found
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


def rule_conflicts(
    rules: Sequence[SchoolRule], days: Sequence[TeachingDay]
) -> tuple[tuple[SchoolRule, SchoolRule], ...]:
    """Pairs of hard rules that cannot both be met on these teaching days."""
    days = sorted(days, key=lambda item: item.day)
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
                blocking = _weekly_minimum_conflicts(rule, unavailabilities, days)
            else:
                blocking = _swap_target_conflicts(rule, teacher_id, unavailabilities, days)
            # Keyed by identity: each pair appears once, in the order first seen.
            for other in blocking:
                pairs.setdefault((id(rule), id(other)), (rule, other))
    return tuple(pairs.values())
