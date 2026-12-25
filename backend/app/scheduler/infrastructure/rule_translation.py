"""School rules of an organization as engine primitives (W04 to W06).

``TRANSLATORS`` holds every rule kind the engine obeys: the API accepts only
these kinds. ``in_force_on`` is the only authority for dates, and a rule that is
off or to be confirmed never gets here.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from itertools import groupby
from typing import NamedTuple, Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import and_, literal, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app import models
from app.scheduler.domain.block_shape import AssignmentShape, BlockException, BlockRules
from app.scheduler.domain.calendar import Period, normalize_period
from app.scheduler.domain.candidate import Unavailability, UnavailableResource
from app.scheduler.domain.class_day_shape import ShortDay
from app.scheduler.domain.day_swap import DaySwap
from app.scheduler.domain.rule_primitives import (
    AssignmentBlock,
    ClassHourRules,
    ClassOrder,
    ModuleHold,
    Pin,
    RoleMarginDay,
    RoomChoice,
    SchoolRuleSet,
    SimultaneousLimit,
    TeacherWeekLimit,
)
from app.scheduler.domain.school_rules import (
    RuleKind,
    RuleStatus,
    RuleStrength,
    RuleTarget,
    SchoolRule,
    TargetKind,
    TargetRole,
    effective_status,
    in_force_on,
    proportional_minutes,
    rule_sentence,
)
from app.scheduler.infrastructure.pin_resolution import resolve_pins

WHOLE_DAY = (time(0, 0), time(23, 59))


class RuleAssignment(Protocol):
    assignment_id: int
    teacher_id: int
    subject_id: int | None
    class_ids: tuple[int, ...]
    # ``None`` marks a hypothetical lesson that has no planning assignment rooms.
    eligible_room_ids: frozenset[int] | None


class LessonScope(NamedTuple):
    """A hypothetical lesson, for readers that have no planning assignment."""

    assignment_id: int
    teacher_id: int
    subject_id: int | None
    class_ids: tuple[int, ...]
    eligible_room_ids: frozenset[int] | None = None


@dataclass(frozen=True)
class RuleScope:
    """What the rules are applied to: the dates, the lessons and their buildings."""

    timezone_name: str
    dates: tuple[date, ...]
    # Room choices resolve only for assignments that declare ``eligible_room_ids``;
    # a hypothetical lesson scope declares ``None``.
    assignments: Sequence[RuleAssignment]
    building_on: Callable[[int, date], int | None]
    # With one building, a building limit has nothing to tell apart.
    has_buildings: bool
    class_hours: ClassHourRules | None = None
    lesson_minutes: int = 60
    # Names for the rule sentences the engine reports.
    names: Mapping[tuple[TargetKind, int], str] = field(default_factory=dict)
    # The block values of the subjects; only the planning snapshot needs them.
    block_shapes: tuple[AssignmentShape, ...] = ()
    # Room facts for the room rules, computers and room courses (W21, W22).
    room_capacities: Mapping[int, int] = field(default_factory=dict)
    room_computers: Mapping[int, int] = field(default_factory=dict)
    room_courses: Mapping[int, frozenset[int]] = field(default_factory=dict)
    class_courses: Mapping[int, int] = field(default_factory=dict)
    class_sizes: Mapping[int, int] = field(default_factory=dict)
    technological_subjects: frozenset[int] = frozenset()
    computer_subjects: frozenset[int] = frozenset()
    # The grid periods and the building whose grid a class follows. Only the planning
    # snapshot fills them: a reader without them gets no pins.
    periods_by_date: Mapping[date, Sequence[Period]] | None = None
    grid_building_on: Callable[[int, date], int | None] = lambda class_id, day: None
    precedences: tuple[tuple[int, int], ...] = ()
    # Where each room is and which buildings have their own grid: a fixed lesson in a
    # place (S20) takes the rooms and the periods of the place.
    room_building: Mapping[int, int] = field(default_factory=dict)
    own_grid_buildings: frozenset[int] = frozenset()


SwappedDays = dict[tuple[int, date, int | None], date]


class RuleEffects(NamedTuple):
    unavailable: tuple[Unavailability, ...]
    school_rules: SchoolRuleSet | None
    # (teacher, date, building or None for every building) -> date whose marks count.
    swapped_days: SwappedDays
    swaps: tuple[DaySwap, ...] = ()


@dataclass
class _Sink:
    unavailable: list[Unavailability] = field(default_factory=list)
    blocks: list[AssignmentBlock] = field(default_factory=list)
    swapped_days: SwappedDays = field(default_factory=dict)
    swaps: set[DaySwap] = field(default_factory=set)
    limits: list[TeacherWeekLimit] = field(default_factory=list)
    margins: list[RoleMarginDay] = field(default_factory=list)
    exceptions: list[BlockException] = field(default_factory=list)
    windows: list[SchoolRule] = field(default_factory=list)
    module_holds: list[ModuleHold] = field(default_factory=list)
    simultaneous_limits: list[SimultaneousLimit] = field(default_factory=list)
    room_rules: list[tuple[SchoolRule, tuple[date, ...]]] = field(default_factory=list)
    room_choices: list[RoomChoice] = field(default_factory=list)
    class_orders: list[ClassOrder] = field(default_factory=list)
    pins: list[Pin] = field(default_factory=list)


# ------------------------------------------------------------------ loading


_NAMED_MODELS = {
    TargetKind.CLASS: models.Class,
    TargetKind.SUBJECT: models.Subject,
    TargetKind.MODULE: models.Module,
    TargetKind.COURSE: models.Course,
    TargetKind.ROOM: models.Room,
    TargetKind.BUILDING: models.SchoolBuilding,
}


class TargetInfo(NamedTuple):
    name: str
    archived: bool


Directory = dict[tuple[TargetKind, int], TargetInfo]


async def load_target_directory(
    db: AsyncSession, organization_id: int, rules: Sequence[SchoolRule]
) -> Directory:
    """Name and archive state of every target, one query per kind in use."""
    wanted: dict[TargetKind, set[int]] = defaultdict(set)
    for rule in rules:
        for target in rule.targets:
            wanted[target.kind].add(target.id)
    found: Directory = {}
    for kind, ids in wanted.items():
        if kind is TargetKind.TEACHER:
            membership = models.OrganizationMembership
            query = (
                select(
                    models.Teacher.id,
                    membership.organization_display_name,
                    ~and_(
                        membership.lifecycle_status == models.MembershipLifecycleStatus.active,
                        membership.can_teach.is_(True),
                    ),
                )
                .join(
                    membership,
                    and_(
                        membership.id == models.Teacher.organization_membership_id,
                        membership.organization_id == organization_id,
                    ),
                )
                .where(models.Teacher.organization_id == organization_id)
                .where(models.Teacher.id.in_(ids))
            )
        else:
            model = _NAMED_MODELS[kind]
            query = select(
                model.id, model.name, getattr(model, "is_archived", literal(False))
            ).where(model.organization_id == organization_id, model.id.in_(ids))
        for identity, name, archived in (await db.execute(query)).all():
            found[(kind, identity)] = TargetInfo(name, bool(archived))
    return found


def school_rule_from_row(row: models.SchoolRule) -> SchoolRule:
    targets = tuple(
        RuleTarget(kind, identity, TargetRole(target.role))
        for target in row.targets
        for kind in TargetKind
        if (identity := getattr(target, f"{kind.value}_id")) is not None
    )
    return SchoolRule(
        kind=RuleKind(row.kind),
        targets=targets,
        target_count=row.target_count,
        strength=RuleStrength(row.strength),
        status=RuleStatus(row.status),
        starts_on=row.starts_on,
        ends_on=row.ends_on,
        weekdays=tuple(row.weekdays or ()),
        dates=tuple(row.dates or ()),
        repeat_weeks=row.repeat_weeks,
        repeat_anchor=row.repeat_anchor,
        start_time=row.start_time,
        end_time=row.end_time,
        params=dict(row.params),
        id=row.id,
    )


async def load_school_rules(db: AsyncSession, organization_id: int) -> tuple[SchoolRule, ...]:
    """The rules of one organization that are effectively active."""
    rows = await db.scalars(
        select(models.SchoolRule)
        .options(selectinload(models.SchoolRule.targets))
        .where(
            models.SchoolRule.organization_id == organization_id,
            models.SchoolRule.status == RuleStatus.ACTIVE,
        )
        .order_by(models.SchoolRule.id)
        # A rule already in the session may hold targets that were since deleted.
        .execution_options(populate_existing=True)
    )
    return tuple(
        rule
        for rule in map(school_rule_from_row, rows.all())
        if effective_status(rule) is RuleStatus.ACTIVE
    )


async def load_class_hour_rules(
    db: AsyncSession, organization_id: int, *, has_buildings: bool
) -> ClassHourRules | None:
    """The class limits, short day and lunch turns of one school; ``None`` when all are off."""
    settings = await db.scalar(
        select(models.OrganizationGridSettings).where(
            models.OrganizationGridSettings.organization_id == organization_id
        )
    )
    rows = await db.scalars(
        select(models.BuildingLunchTurn)
        .where(models.BuildingLunchTurn.organization_id == organization_id)
        .order_by(models.BuildingLunchTurn.building_id, models.BuildingLunchTurn.start_time)
    )
    turns: dict[int | None, list[tuple[int, int]]] = {}
    for row in rows.all():
        # A single building has nothing to tell apart: its classes carry no building.
        turns.setdefault(row.building_id if has_buildings else None, []).append(
            (
                row.start_time.hour * 60 + row.start_time.minute,
                row.end_time.hour * 60 + row.end_time.minute,
            )
        )
    hours = ClassHourRules(
        lunch_turns=tuple((building_id, tuple(value)) for building_id, value in turns.items())
    )
    if settings is not None:
        hours = replace(
            hours,
            max_day_minutes=settings.class_max_day_minutes,
            max_week_minutes=settings.class_max_week_minutes,
            short_day=ShortDay(
                settings.short_day_single_minutes,
                settings.short_day_each_minutes,
                settings.short_day_with_group_minutes,
            )
            if settings.short_day_enabled
            else None,
        )
    return hours or None


# ------------------------------------------------------------------ periods


def _existing_time(day: date, value: time, zone: ZoneInfo, outward: int) -> time:
    """``value``, or the nearest minute that exists once on a clock-change day."""
    moment = datetime.combine(day, value)
    for minutes in range(121):
        for sign in (outward, -outward):
            shifted = moment + timedelta(minutes=sign * minutes)
            folds = {shifted.replace(tzinfo=zone, fold=fold).utcoffset() for fold in (0, 1)}
            if shifted.date() == day and len(folds) == 1:
                return shifted.time()
    raise ValueError("The school timezone has no unambiguous time near the rule hours.")


def _rule_period(rule: SchoolRule, day: date, timezone_name: str) -> Period:
    zone = ZoneInfo(timezone_name)
    start, end = (rule.start_time, rule.end_time) if rule.start_time else WHOLE_DAY
    return normalize_period(
        day,
        _existing_time(day, start, zone, -1),
        _existing_time(day, end, zone, 1),
        timezone_name,
    )


# ------------------------------------------------------------------ translators


def _reached_classes(rule: SchoolRule, class_ids: Iterable[int]) -> list[int]:
    included = rule.ids(TargetKind.CLASS)
    excepted = rule.ids(TargetKind.CLASS, TargetRole.EXCEPT)
    return [
        class_id
        for class_id in class_ids
        if (not included or class_id in included) and class_id not in excepted
    ]


def _block_assignments(
    rule: SchoolRule,
    scope: RuleScope,
    days: Sequence[date],
    assignments: Iterable[RuleAssignment],
    sink: _Sink,
) -> None:
    """Block each assignment for the classes and physical buildings the rule reaches."""
    buildings = rule.ids(TargetKind.BUILDING) if scope.has_buildings else frozenset()
    # One period per day, shared by every assignment: building them is what costs.
    periods = [(day, _rule_period(rule, day, scope.timezone_name)) for day in days]
    sentence = _sentence_of(rule, scope)
    for assignment in assignments:
        class_ids = _reached_classes(rule, assignment.class_ids)
        if not class_ids:
            continue
        sink.blocks.extend(
            AssignmentBlock(assignment.assignment_id, period, rule.id, sentence)
            for day, period in periods
            if not buildings
            or any(scope.building_on(class_id, day) in buildings for class_id in class_ids)
        )


def _translate_unavailable(
    rule: SchoolRule, scope: RuleScope, days: Sequence[date], sink: _Sink
) -> None:
    teachers = rule.ids(TargetKind.TEACHER)
    by_class = any(target.kind is TargetKind.CLASS for target in rule.targets)
    by_building = scope.has_buildings and bool(rule.ids(TargetKind.BUILDING))
    if by_building or (teachers and by_class):
        _block_assignments(
            rule,
            scope,
            days,
            (row for row in scope.assignments if not teachers or row.teacher_id in teachers),
            sink,
        )
        return
    if teachers:
        resource = UnavailableResource.TEACHER
        identities = teachers & {row.teacher_id for row in scope.assignments}
    else:
        resource = UnavailableResource.CLASS
        identities = rule.ids(TargetKind.CLASS) & {
            class_id for row in scope.assignments for class_id in row.class_ids
        }
    sink.unavailable.extend(
        Unavailability.physical(resource, identity, _rule_period(rule, day, scope.timezone_name))
        for identity in identities
        for day in days
    )


def _translate_block_exception(
    rule: SchoolRule, scope: RuleScope, days: Sequence[date], sink: _Sink
) -> None:
    """Only subjects that already have block values get an exception."""
    teachers = rule.ids(TargetKind.TEACHER)
    classes = rule.ids(TargetKind.CLASS)
    subjects = rule.ids(TargetKind.SUBJECT)
    blocked = {row.assignment_id for row in scope.block_shapes if row.limits is not None}
    sink.exceptions.extend(
        BlockException(
            row.assignment_id,
            tuple(days),
            rule.params.get("block_min"),
            rule.params.get("block_max"),
            rule.params.get("block_day_max"),
            rule.params.get("block_single_shift") is False,
        )
        for row in scope.assignments
        if row.assignment_id in blocked
        and (not teachers or row.teacher_id in teachers)
        and (not classes or classes.intersection(row.class_ids))
        and (not subjects or row.subject_id in subjects)
    )


def _translate_no_lessons(
    rule: SchoolRule, scope: RuleScope, days: Sequence[date], sink: _Sink
) -> None:
    subjects = rule.ids(TargetKind.SUBJECT)
    teachers = rule.ids(TargetKind.TEACHER)
    modules = rule.ids(TargetKind.MODULE)
    if modules:
        sentence = _sentence_of(rule, scope)
        buildings = rule.ids(TargetKind.BUILDING) if scope.has_buildings else frozenset()
        for assignment in scope.assignments:
            if assignment.subject_id not in subjects:
                continue
            if teachers and assignment.teacher_id not in teachers:
                continue
            class_ids = _reached_classes(rule, assignment.class_ids)
            if not class_ids:
                continue
            hold_days = tuple(
                day
                for day in days
                if not buildings
                or any(scope.building_on(class_id, day) in buildings for class_id in class_ids)
            )
            if not hold_days:
                continue
            for module_id in sorted(modules):
                sink.module_holds.append(
                    ModuleHold(assignment.assignment_id, module_id, hold_days, rule.id, sentence)
                )
        return
    _block_assignments(
        rule,
        scope,
        days,
        (
            row
            for row in scope.assignments
            if row.subject_id in subjects and (not teachers or row.teacher_id in teachers)
        ),
        sink,
    )


def _window_covers(rule: SchoolRule, day: date) -> bool:
    if effective_status(rule) is not RuleStatus.ACTIVE:
        return False
    if rule.starts_on and day < rule.starts_on:
        return False
    return not (rule.ends_on and day > rule.ends_on)


def _clock_period(day: date, start: time, end: time, timezone_name: str) -> Period:
    zone = ZoneInfo(timezone_name)
    return normalize_period(
        day,
        _existing_time(day, start, zone, -1),
        _existing_time(day, end, zone, 1),
        timezone_name,
    )


def _merged_hours(rules: Sequence[SchoolRule]) -> list[tuple[time, time]]:
    merged: list[tuple[time, time]] = []
    for start, end in sorted((rule.start_time, rule.end_time) for rule in rules):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _day_gaps(hours: Sequence[tuple[time, time]]) -> list[tuple[time, time]]:
    first, last = time(0, 0), time(23, 59)
    if not hours:
        return [(first, last)]
    gaps = []
    if first < hours[0][0]:
        gaps.append((first, hours[0][0]))
    for (_start, previous_end), (next_start, _end) in zip(hours, hours[1:], strict=False):
        if previous_end < next_start:
            gaps.append((previous_end, next_start))
    if hours[-1][1] < last:
        gaps.append((hours[-1][1], last))
    return gaps


def _translate_subject_window(
    rule: SchoolRule, scope: RuleScope, days: Sequence[date], sink: _Sink
) -> None:
    sink.windows.append(rule)


def _resolve_subject_windows(scope: RuleScope, sink: _Sink) -> None:
    if not sink.windows:
        return
    window_rules = sorted(sink.windows, key=lambda row: row.id or 0)
    for assignment in scope.assignments:
        for day in scope.dates:
            reaching = []
            for rule in window_rules:
                if assignment.subject_id not in rule.ids(TargetKind.SUBJECT):
                    continue
                class_ids = _reached_classes(rule, assignment.class_ids)
                if not class_ids:
                    continue
                buildings = rule.ids(TargetKind.BUILDING) if scope.has_buildings else frozenset()
                if buildings and not any(
                    scope.building_on(class_id, day) in buildings for class_id in class_ids
                ):
                    continue
                if _window_covers(rule, day):
                    reaching.append(rule)
            if not reaching:
                continue
            allowed = _merged_hours(
                [
                    rule
                    for rule in reaching
                    if in_force_on(rule, day) and rule.start_time and rule.end_time
                ]
            )
            cause = min(reaching, key=lambda row: (row.id is None, row.id or 0))
            rule_id = cause.id
            sentence = _sentence_of(cause, scope)
            for start, end in _day_gaps(allowed):
                sink.blocks.append(
                    AssignmentBlock(
                        assignment.assignment_id,
                        _clock_period(day, start, end, scope.timezone_name),
                        rule_id,
                        sentence,
                    )
                )


def _translate_max_simultaneous(
    rule: SchoolRule, scope: RuleScope, days: Sequence[date], sink: _Sink
) -> None:
    subjects = rule.ids(TargetKind.SUBJECT)
    sink.simultaneous_limits.append(
        SimultaneousLimit(
            tuple(
                sorted(row.assignment_id for row in scope.assignments if row.subject_id in subjects)
            ),
            tuple(days),
            rule.params["max_teachers"],
            rule.id,
            _sentence_of(rule, scope),
            subject_ids=tuple(sorted(subjects)),
        )
    )


def _translate_room_rule(
    rule: SchoolRule, scope: RuleScope, days: Sequence[date], sink: _Sink
) -> None:
    if days:
        sink.room_rules.append((rule, tuple(days)))


def _room_level(rule: SchoolRule) -> int:
    if rule.ids(TargetKind.CLASS):
        return 4
    if rule.ids(TargetKind.TEACHER):
        return 3
    if rule.ids(TargetKind.SUBJECT):
        return 2
    if rule.ids(TargetKind.COURSE):
        return 1
    return 0


def _reaches_room_rule(rule: SchoolRule, assignment: RuleAssignment, scope: RuleScope) -> bool:
    teachers = rule.ids(TargetKind.TEACHER)
    subjects = rule.ids(TargetKind.SUBJECT)
    if teachers and assignment.teacher_id not in teachers:
        return False
    if subjects and assignment.subject_id not in subjects:
        return False
    if (
        rule.params.get("technological_only")
        and assignment.subject_id not in scope.technological_subjects
    ):
        return False
    included = rule.ids(TargetKind.CLASS)
    excepted = rule.ids(TargetKind.CLASS, TargetRole.EXCEPT)
    courses = rule.ids(TargetKind.COURSE)
    for class_id in assignment.class_ids:
        if included and class_id not in included:
            continue
        if class_id in excepted:
            continue
        if courses and scope.class_courses.get(class_id) not in courses:
            continue
        return True
    return False


def _too_small_rooms(
    required_union: frozenset[int],
    allowed: set[int],
    assignment: RuleAssignment,
    scope: RuleScope,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Only when no room the rules allow is eligible and every required room lacks seats."""
    if allowed or not required_union:
        return (), ()
    if not scope.room_capacities or not scope.class_sizes:
        return (), ()
    if any(class_id not in scope.class_sizes for class_id in assignment.class_ids):
        return (), ()
    if any(room_id not in scope.room_capacities for room_id in required_union):
        return (), ()
    needed = sum(scope.class_sizes[class_id] for class_id in assignment.class_ids)
    if any(scope.room_capacities[room_id] >= needed for room_id in required_union):
        return (), ()
    small = [
        (scope.names.get((TargetKind.ROOM, room_id), str(room_id)), scope.room_capacities[room_id])
        for room_id in sorted(required_union)
    ]
    return (
        tuple(name for name, _seats in small),
        tuple(f"{name}: {seats} lugares para {needed} alunos" for name, seats in small),
    )


class _RoomResolution(NamedTuple):
    allowed: frozenset[int] | None
    preferred: tuple[int, ...]
    relaxed: tuple[int, ...]
    course_rooms: tuple[int, ...]
    sentence: str = ""
    rule_id: int | None = None
    too_small: tuple[str, ...] = ()
    too_small_detail: tuple[str, ...] = ()

    @property
    def effect(self) -> tuple:
        return (self.allowed, self.preferred, self.relaxed, self.course_rooms)

    @property
    def identity(self) -> bool:
        return (
            self.allowed is None
            and not self.preferred
            and not self.relaxed
            and not self.course_rooms
        )


def _resolve_room(
    assignment: RuleAssignment,
    rules: Sequence[tuple[SchoolRule, bool]],
    scope: RuleScope,
) -> _RoomResolution:
    eligible = frozenset(assignment.eligible_room_ids or ())
    forbidden: set[int] = set()
    reserved_reach: dict[int, bool] = {}
    required: list[SchoolRule] = []
    preferred_rules: list[SchoolRule] = []
    exceptions: list[SchoolRule] = []
    forbidden_rules: list[SchoolRule] = []
    reserved_rules: list[SchoolRule] = []
    for rule, reaching in rules:
        rooms = rule.ids(TargetKind.ROOM)
        if rule.kind is RuleKind.ROOM_RESERVED:
            for room_id in rooms:
                reserved_reach[room_id] = reserved_reach.get(room_id, False) or reaching
            if not reaching:
                reserved_rules.append(rule)
            continue
        if not reaching:
            continue
        if rule.kind is RuleKind.ROOM_FORBIDDEN:
            forbidden.update(rooms)
            forbidden_rules.append(rule)
        elif rule.kind is RuleKind.ROOM_REQUIRED:
            required.append(rule)
        elif rule.kind is RuleKind.ROOM_PREFERRED:
            preferred_rules.append(rule)
        elif rule.kind is RuleKind.ROOM_EXCEPTION:
            exceptions.append(rule)
    reserved = {room_id for room_id, reached in reserved_reach.items() if not reached}
    allowed = set(eligible)
    removed = forbidden | reserved
    restricted = bool(removed & allowed)
    allowed -= removed

    requires_computers = assignment.subject_id in scope.computer_subjects
    waives_computers = any(rule.params.get("without_computers") is True for rule in exceptions)
    if requires_computers and not waives_computers:
        filtered = {room_id for room_id in allowed if scope.room_computers.get(room_id, 0) >= 1}
        restricted = restricted or filtered != allowed
        allowed = filtered

    required_union = frozenset()
    chosen_required: list[SchoolRule] = []
    relaxed_rooms: tuple[int, ...] = ()
    too_small: tuple[str, ...] = ()
    too_small_detail: tuple[str, ...] = ()
    if required:
        best_level = max(_room_level(rule) for rule in required)
        chosen_required = [rule for rule in required if _room_level(rule) == best_level]
        required_union = frozenset().union(*(rule.ids(TargetKind.ROOM) for rule in chosen_required))
        other_rooms = any(rule.params.get("other_rooms") is True for rule in exceptions)
        if other_rooms:
            relaxed_rooms = tuple(sorted(required_union))
        else:
            allowed &= required_union
            restricted = True
            too_small, too_small_detail = _too_small_rooms(
                required_union, allowed, assignment, scope
            )

    ordered_preferred: list[int] = []
    seen_preferred: set[int] = set()
    for rule in sorted(preferred_rules, key=lambda row: row.id or 0):
        for room_id in rule.params.get("room_order", ()):
            if room_id not in seen_preferred:
                seen_preferred.add(room_id)
                ordered_preferred.append(room_id)
    class_courses = {
        scope.class_courses[class_id]
        for class_id in assignment.class_ids
        if class_id in scope.class_courses
    }
    course_rooms = tuple(
        room_id
        for room_id in sorted(scope.room_courses)
        if scope.room_courses[room_id] & class_courses
    )
    preferred = tuple(dict.fromkeys((*relaxed_rooms, *ordered_preferred)))
    if chosen_required:
        causes: Sequence[SchoolRule] = chosen_required
    elif forbidden_rules:
        causes = forbidden_rules
    elif reserved_rules:
        causes = reserved_rules
    elif preferred_rules:
        causes = preferred_rules
    else:
        causes = exceptions
    cause = min(causes, key=lambda row: row.id or 0) if causes else None
    return _RoomResolution(
        frozenset(allowed) if restricted else None,
        preferred,
        relaxed_rooms,
        course_rooms,
        _sentence_of(cause, scope) if cause is not None else "",
        cause.id if cause is not None else None,
        too_small,
        too_small_detail,
    )


def _effect_sort_key(effect: tuple) -> tuple:
    allowed, preferred, relaxed, course_rooms = effect
    return (
        allowed is None,
        () if allowed is None else tuple(sorted(allowed)),
        preferred,
        relaxed,
        course_rooms,
    )


def _resolve_room_mask(
    mask: int,
    cache: dict[int, _RoomResolution],
    rules: Sequence[SchoolRule],
    reaches: Sequence[bool],
    assignment: RuleAssignment,
    scope: RuleScope,
) -> _RoomResolution:
    found = cache.get(mask)
    if found is not None:
        return found
    selected: list[tuple[SchoolRule, bool]] = []
    bits = mask
    while bits:
        bit = (bits & -bits).bit_length() - 1
        bits &= bits - 1
        selected.append((rules[bit], reaches[bit]))
    resolved = _resolve_room(assignment, selected, scope)
    cache[mask] = resolved
    return resolved


def _resolve_room_choices(scope: RuleScope, sink: _Sink) -> None:
    if not (sink.room_rules or scope.computer_subjects or scope.room_courses):
        return
    ordered = sorted(
        sink.room_rules,
        key=lambda item: (item[0].id is None, item[0].id or 0, item[0].kind.value),
    )
    rules = [rule for rule, _days in ordered]
    day_masks: dict[date, int] = {}
    for bit, (_rule, days) in enumerate(ordered):
        flag = 1 << bit
        for day in days:
            day_masks[day] = day_masks.get(day, 0) | flag
    all_days = tuple(scope.dates)
    for assignment in scope.assignments:
        if assignment.eligible_room_ids is None:
            continue
        reaches = [_reaches_room_rule(rule, assignment, scope) for rule in rules]
        relevant_mask = 0
        for bit, rule in enumerate(rules):
            if rule.kind is RuleKind.ROOM_RESERVED or reaches[bit]:
                relevant_mask |= 1 << bit
        cache: dict[int, _RoomResolution] = {}

        if relevant_mask == 0:
            empty = _resolve_room_mask(0, cache, rules, reaches, assignment, scope)
            if empty.identity:
                continue
            if all_days:
                sink.room_choices.append(_room_choice(assignment.assignment_id, empty, ()))
            continue
        groups: dict[tuple, tuple[_RoomResolution, list[date]]] = {}
        for day in all_days:
            resolution = _resolve_room_mask(
                day_masks.get(day, 0) & relevant_mask,
                cache,
                rules,
                reaches,
                assignment,
                scope,
            )
            effect = resolution.effect
            entry = groups.get(effect)
            if entry is None:
                groups[effect] = (resolution, [day])
            else:
                entry[1].append(day)
        non_identity = {effect: value for effect, value in groups.items() if not value[0].identity}
        if not non_identity:
            continue
        if len(non_identity) == 1:
            effect, (resolution, days) = next(iter(non_identity.items()))
            if len(days) == len(all_days):
                sink.room_choices.append(_room_choice(assignment.assignment_id, resolution, ()))
                continue
        specific_count = sum(len(value[1]) for value in non_identity.values())
        ordered_groups = sorted(
            non_identity.items(), key=lambda item: (-len(item[1][1]), _effect_sort_key(item[0]))
        )
        large_effect, (large_resolution, large_days) = ordered_groups[0]
        fallback_count = 1 + len(all_days) - len(large_days)
        if fallback_count < specific_count:
            sink.room_choices.append(_room_choice(assignment.assignment_id, large_resolution, ()))
            for effect, (resolution, days) in groups.items():
                if effect == large_effect:
                    continue
                sink.room_choices.append(
                    _room_choice(assignment.assignment_id, resolution, tuple(days))
                )
        else:
            for resolution, days in non_identity.values():
                sink.room_choices.append(
                    _room_choice(assignment.assignment_id, resolution, tuple(days))
                )


def _room_choice(
    assignment_id: int, resolution: _RoomResolution, days: tuple[date, ...]
) -> RoomChoice:
    return RoomChoice(
        assignment_id,
        days,
        resolution.allowed,
        resolution.preferred,
        resolution.relaxed,
        resolution.course_rooms,
        rule_id=resolution.rule_id,
        sentence=resolution.sentence,
        too_small=resolution.too_small,
        too_small_detail=resolution.too_small_detail,
    )


def _translate_swap_day(
    rule: SchoolRule, scope: RuleScope, days: Sequence[date], sink: _Sink
) -> None:
    source, target = (date.fromisoformat(rule.params[key]) for key in ("from_date", "to_date"))
    teachers = rule.ids(TargetKind.TEACHER) & {row.teacher_id for row in scope.assignments}
    buildings = (rule.ids(TargetKind.BUILDING) if scope.has_buildings else frozenset()) or {None}
    for teacher_id in teachers:
        if source in days:
            sink.unavailable.append(
                Unavailability.physical(
                    UnavailableResource.TEACHER,
                    teacher_id,
                    _rule_period(rule, source, scope.timezone_name),
                )
            )
        if target not in days:
            continue
        if source in days:
            sink.swaps.add(
                DaySwap(teacher_id, _rule_period(rule, source, scope.timezone_name), target)
            )
        for building_id in buildings:
            key = (teacher_id, target, building_id)
            # Two swaps into one day: the earlier source wins, whatever the row order.
            sink.swapped_days[key] = min(source, sink.swapped_days.get(key, source))


def _iso_weeks(days: Sequence[date]) -> list[tuple[date, ...]]:
    return [tuple(week) for _, week in groupby(sorted(days), key=lambda day: day.isocalendar()[:2])]


def _sentence_of(rule: SchoolRule, scope: RuleScope) -> str:
    named = all((target.kind, target.id) in scope.names for target in rule.targets)
    return rule_sentence(rule, scope.names) if named else ""


def _week_limits(
    rule: SchoolRule,
    scope: RuleScope,
    teacher_id: int,
    week: tuple[date, ...],
    **limits: int | None,
) -> TeacherWeekLimit:
    return TeacherWeekLimit(
        teacher_id,
        week,
        tuple(sorted(rule.ids(TargetKind.CLASS))),
        rule_id=rule.id,
        sentence=_sentence_of(rule, scope),
        **limits,
    )


def _translate_teacher_hours(
    rule: SchoolRule, scope: RuleScope, days: Sequence[date], sink: _Sink
) -> None:
    for week in _iso_weeks(days):
        values = {f"{key}_minutes": rule.params.get(f"{key}_minutes") for key in ("min", "max")}
        if rule.params.get("proportional"):
            values = {
                key: value
                if value is None
                else proportional_minutes(
                    value,
                    school_days=len(week),
                    week_days=len(rule.weekdays) or 5,
                    lesson_minutes=scope.lesson_minutes,
                )
                for key, value in values.items()
            }
        sink.limits.extend(
            _week_limits(rule, scope, teacher_id, week, **values)
            for teacher_id in rule.ids(TargetKind.TEACHER)
        )


def _translate_teacher_days(
    rule: SchoolRule, scope: RuleScope, days: Sequence[date], sink: _Sink
) -> None:
    for week in _iso_weeks(days):
        sink.limits.extend(
            _week_limits(rule, scope, teacher_id, week, max_days=rule.params["max_days"])
            for teacher_id in rule.ids(TargetKind.TEACHER)
        )


def _translate_role_margin(
    rule: SchoolRule, scope: RuleScope, days: Sequence[date], sink: _Sink
) -> None:
    # Whole Monday to Friday weeks: a holiday keeps its share of the average (W14).
    mondays = {day - timedelta(days=day.weekday()) for day in scope.dates}
    sink.margins.extend(
        RoleMarginDay(teacher_id, day, rule.params["margin_percent"])
        for teacher_id in rule.ids(TargetKind.TEACHER)
        for monday in mondays
        for offset in range(5)
        if in_force_on(rule, day := monday + timedelta(days=offset))
    )


def _translate_class_order(
    rule: SchoolRule, scope: RuleScope, days: Sequence[date], sink: _Sink
) -> None:
    """A balance carries its difference; a priority carries none.

    A rule orders only the classes its teacher teaches: a balance needs two of them.
    """
    classes = set(rule.ids(TargetKind.CLASS))
    difference = rule.params.get("max_difference_minutes")
    for teacher_id in sorted(rule.ids(TargetKind.TEACHER)):
        taught = classes.intersection(
            class_id
            for row in scope.assignments
            if row.teacher_id == teacher_id
            for class_id in row.class_ids
        )
        if len(taught) >= (1 if difference is None else 2):
            sink.class_orders.append(ClassOrder(teacher_id, tuple(taught), tuple(days), difference))


def _translate_fixed_lesson(
    rule: SchoolRule, scope: RuleScope, days: Sequence[date], sink: _Sink
) -> None:
    window = {day: _rule_period(rule, day, scope.timezone_name) for day in days}
    sink.pins.extend(resolve_pins(rule, scope, days, window, _sentence_of(rule, scope)))


TRANSLATORS: dict[RuleKind, Callable[[SchoolRule, RuleScope, Sequence[date], _Sink], None]] = {
    RuleKind.UNAVAILABLE: _translate_unavailable,
    RuleKind.SWAP_DAY: _translate_swap_day,
    RuleKind.NO_LESSONS: _translate_no_lessons,
    RuleKind.SUBJECT_WINDOW: _translate_subject_window,
    RuleKind.MAX_SIMULTANEOUS: _translate_max_simultaneous,
    RuleKind.BLOCK_EXCEPTION: _translate_block_exception,
    RuleKind.TEACHER_HOURS: _translate_teacher_hours,
    RuleKind.TEACHER_DAYS: _translate_teacher_days,
    RuleKind.ROLE_MARGIN: _translate_role_margin,
    RuleKind.BALANCE_CLASSES: _translate_class_order,
    RuleKind.PRIORITY_CLASSES: _translate_class_order,
    RuleKind.ROOM_REQUIRED: _translate_room_rule,
    RuleKind.ROOM_PREFERRED: _translate_room_rule,
    RuleKind.ROOM_RESERVED: _translate_room_rule,
    RuleKind.ROOM_FORBIDDEN: _translate_room_rule,
    RuleKind.ROOM_EXCEPTION: _translate_room_rule,
    RuleKind.FIXED_LESSON: _translate_fixed_lesson,
}


def subject_window_hours(
    rules: Iterable[SchoolRule], scope: RuleScope, lessons: Sequence[LessonScope]
) -> dict[int, tuple[Period, ...]]:
    """The hours the subject windows close to each hypothetical lesson, by its identity."""
    windows = [rule for rule in rules if rule.kind is RuleKind.SUBJECT_WINDOW]
    if not windows or not lessons:
        return {}
    found = translate_rules(windows, replace(scope, assignments=lessons)).school_rules
    closed: defaultdict[int, list[Period]] = defaultdict(list)
    for block in found.assignment_blocks if found else ():
        closed[block.assignment_id].append(block.period)
    return {identity: tuple(periods) for identity, periods in closed.items()}


def translate_rules(rules: Iterable[SchoolRule], scope: RuleScope) -> RuleEffects:
    """Deterministic primitives: duplicates and row order do not change them."""
    sink = _Sink()
    for rule in rules:
        days = [day for day in scope.dates if in_force_on(rule, day)]
        # A margin averages the whole week; a window restricts even days off its weekdays.
        if days or rule.kind in (RuleKind.ROLE_MARGIN, RuleKind.SUBJECT_WINDOW):
            TRANSLATORS[rule.kind](rule, scope, days, sink)
    _resolve_subject_windows(scope, sink)
    _resolve_room_choices(scope, sink)
    unavailable = sorted(
        set(sink.unavailable),
        key=lambda row: (
            row.resource_type.value,
            row.resource_id,
            row.period.start_utc,
            row.period.end_utc,
        ),
    )
    return RuleEffects(
        tuple(unavailable),
        SchoolRuleSet.of(
            sink.blocks,
            scope.class_hours,
            sink.limits,
            sink.margins,
            BlockRules(scope.block_shapes, tuple(sink.exceptions)) if scope.block_shapes else None,
            sink.module_holds,
            sink.simultaneous_limits,
            sink.room_choices,
            sink.class_orders,
            sink.pins,
        ),
        sink.swapped_days,
        tuple(sink.swaps),
    )
