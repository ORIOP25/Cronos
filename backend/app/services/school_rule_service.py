"""School rules with dates (F4-D17..D25): changes, preview and preflight warnings.

What a rule forbids is decided by ``translate_rules``, the same translation the
engine uses; what it says is decided by ``rule_sentence``. A rule never changes
a lesson here (F4-I03). Every change records a scheduler change, which counts
for the engine only when the rule was or is effectively active.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Sequence
from dataclasses import asdict, replace
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from typing import NamedTuple
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app import models, schemas
from app.core.exceptions import AppError
from app.scheduler.domain.availability_marks import alternation_week
from app.scheduler.domain.calendar import Period, normalize_period
from app.scheduler.domain.candidate import SchedulingStrategy, building_of_class_on
from app.scheduler.domain.capacity import is_released_from_window
from app.scheduler.domain.rule_primitives import TeacherWeekLimit
from app.scheduler.domain.school_rules import (
    BuildingOn,
    RuleKind,
    RuleState,
    RuleStatus,
    SchoolRule,
    SchoolRuleError,
    TargetKind,
    TaughtLesson,
    TeachingDay,
    effective_status,
    rule_conflicts,
    rule_sentence,
    state_on,
    validate_rule,
)
from app.scheduler.domain.teacher_limits import TeacherWeeks
from app.scheduler.infrastructure import operations
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
    SchedulerVersionV1,
)
from app.scheduler.infrastructure.rule_translation import (
    TRANSLATORS,
    Directory,
    LessonScope,
    RuleScope,
    load_target_directory,
    school_rule_from_row,
    translate_rules,
)
from app.scheduler.infrastructure.snapshot import (
    SnapshotConfigurationError,
    _load_buildings,
    _load_calendar,
    load_class_building_days,
)
from app.services.grid_version_service import school_today
from app.services.scheduler_state_service import SchedulerStateService, record_scheduler_change
from app.services.school_plan_service import load_joint_groups

RULES_ROUTE = "/school-rules"


class _PublishedLesson(NamedTuple):
    """The part of a published lesson that a rule can be against."""

    period: Period
    teacher_id: int
    room_id: int | None
    class_id: int
    subject_id: int
    # Shared by the class rows of one joint lesson.
    stable_key: str
    module_ids: frozenset[int] = frozenset()


# ------------------------------------------------------------------ errors


def _not_found(resource: str) -> AppError:
    return AppError(
        kind="not_found",
        code="resource_not_found",
        detail=f"School rule resource not found: {resource}",
        public_context={"resource": resource},
    )


def _refused(code: str) -> AppError:
    return AppError(kind="validation", code=f"SCHOOL_RULE_{code}", detail=code)


# ------------------------------------------------------------------ reading


async def _rows(db: AsyncSession, organization_id: int) -> list[models.SchoolRule]:
    rows = await db.scalars(
        select(models.SchoolRule)
        .options(selectinload(models.SchoolRule.targets))
        .where(models.SchoolRule.organization_id == organization_id)
        .order_by(models.SchoolRule.id)
        .execution_options(populate_existing=True)
    )
    return list(rows.all())


async def load_rule_rows(db: AsyncSession, organization_id: int) -> list[models.SchoolRule]:
    """Every stored rule of one school, ordered by id with its targets loaded."""
    return await _rows(db, organization_id)


def active_rules_from_rows(rows: Sequence[models.SchoolRule]) -> tuple[SchoolRule, ...]:
    """The effectively active rules, without reading the table again."""
    return tuple(
        rule
        for rule in (school_rule_from_row(row) for row in rows if row.status == RuleStatus.ACTIVE)
        if effective_status(rule) is RuleStatus.ACTIVE
    )


async def _row(
    db: AsyncSession, organization_id: int, rule_id: int, *, for_update: bool = False
) -> models.SchoolRule:
    query = (
        select(models.SchoolRule)
        .options(selectinload(models.SchoolRule.targets))
        .where(
            models.SchoolRule.organization_id == organization_id,
            models.SchoolRule.id == rule_id,
        )
        .execution_options(populate_existing=True)
    )
    row = await db.scalar(query.with_for_update() if for_update else query)
    if row is None:
        raise _not_found("school_rule")
    return row


def _sentence(rule: SchoolRule, directory: Directory) -> str:
    return rule_sentence(rule, {key: info.name for key, info in directory.items()})


async def _reads(
    db: AsyncSession, organization_id: int, rows: Sequence[models.SchoolRule]
) -> list[schemas.SchoolRuleDetail]:
    if not rows:
        return []
    rules = [school_rule_from_row(row) for row in rows]
    directory = await load_target_directory(db, organization_id, rules)
    author_ids = {row.created_by_membership_id for row in rows}
    membership = models.OrganizationMembership
    authors = dict(
        (
            await db.execute(
                select(membership.id, membership.organization_display_name).where(
                    membership.organization_id == organization_id,
                    membership.id.in_(author_ids - {None}),
                )
            )
        ).all()
    )
    today = await school_today(db, organization_id)
    reads = []
    for row, rule in zip(rows, rules, strict=True):
        base = schemas.SchoolRuleRead.from_rule(rule, organization_id=organization_id, today=today)
        targets = [
            schemas.SchoolRuleTargetRead(
                kind=target.kind,
                id=target.id,
                role=target.role,
                name=directory[(target.kind, target.id)].name,
                archived=directory[(target.kind, target.id)].archived,
            )
            for target in rule.targets
        ]
        reads.append(
            schemas.SchoolRuleDetail(
                **base.model_dump(exclude={"targets"}),
                targets=targets,
                sentence=_sentence(rule, directory),
                created_by_name=authors.get(row.created_by_membership_id),
                created_at=row.created_at,
            )
        )
    return reads


async def list_rules(db: AsyncSession, organization_id: int) -> list[schemas.SchoolRuleDetail]:
    """Every rule, also the ended and the switched off ones: that is the history (F4-D20)."""
    return await _reads(db, organization_id, await _rows(db, organization_id))


# ------------------------------------------------------------------ checks


async def _missing_teaching_pairs(
    db: AsyncSession,
    organization_id: int,
    teacher_ids: Collection[int],
    class_ids: Collection[int],
    subject_ids: Collection[int] | None = None,
) -> set[tuple[int, int]]:
    """``(teacher, class)`` pairs with no live subject link, of ``subject_ids`` if given.

    A module of a link with its own teacher counts for that teacher, as in the plan.
    """
    link = models.ClassSubjectLink
    selection = models.class_subject_module
    teacher_id = func.coalesce(selection.c.teacher_id, link.teacher_id)
    query = (
        select(teacher_id, link.class_id)
        .join(
            models.Class,
            (models.Class.organization_id == link.organization_id)
            & (models.Class.id == link.class_id),
        )
        .outerjoin(
            selection,
            (selection.c.organization_id == link.organization_id)
            & (selection.c.class_subject_link_id == link.id),
        )
        .where(
            link.organization_id == organization_id,
            link.grade_level == models.Class.grade_level,
            link.class_id.in_(class_ids),
            teacher_id.in_(teacher_ids),
        )
    )
    if subject_ids is not None:
        query = query.where(link.subject_id.in_(subject_ids))
    taught = {tuple(row) for row in (await db.execute(query)).all()}
    return {(teacher, class_id) for teacher in teacher_ids for class_id in class_ids} - taught


async def _check_engine(db: AsyncSession, organization_id: int, rule: SchoolRule) -> None:
    """Only promise what the engine obeys (W02)."""
    if rule.kind not in TRANSLATORS:
        raise _refused("KIND_NOT_SUPPORTED")
    buildings = rule.ids(TargetKind.BUILDING)
    if rule.kind is RuleKind.SWAP_DAY and buildings:
        without_grid = await db.scalar(
            select(models.SchoolBuilding.id)
            .where(
                models.SchoolBuilding.organization_id == organization_id,
                models.SchoolBuilding.id.in_(buildings),
                models.SchoolBuilding.has_own_grid.is_(False),
            )
            .limit(1)
        )
        # It has no marks of its own to swap: the teacher would lose both days.
        if without_grid is not None:
            raise _refused("SWAP_DAY_BUILDING_WITHOUT_GRID")
    if rule.kind in (RuleKind.BALANCE_CLASSES, RuleKind.PRIORITY_CLASSES):
        teachers, classes = rule.ids(TargetKind.TEACHER), rule.ids(TargetKind.CLASS)
        missing = await _missing_teaching_pairs(db, organization_id, teachers, classes)
        # With several teachers, one of them is enough for a class.
        if any(all((teacher, row) in missing for teacher in teachers) for row in classes):
            raise _refused("ASSIGNMENT_REQUIRED")
    modules = rule.ids(TargetKind.MODULE)
    if modules:
        subjects = rule.ids(TargetKind.SUBJECT)
        subjects_of_module = dict(
            (
                await db.execute(
                    select(models.Module.id, models.Module.subject_id).where(
                        models.Module.organization_id == organization_id,
                        models.Module.id.in_(modules),
                    )
                )
            ).all()
        )
        if any(subject_id not in subjects for subject_id in subjects_of_module.values()):
            raise _refused("PARAM_INVALID")


async def _check_targets(
    db: AsyncSession,
    organization_id: int,
    rule: SchoolRule,
    existing: SchoolRule | None = None,
) -> Directory:
    """Every target is of this school; an archived one only stays where it already was."""
    directory = await load_target_directory(db, organization_id, [rule])
    kept = {(t.kind, t.id) for t in existing.targets} if existing else set()
    for target in rule.targets:
        key = (target.kind, target.id)
        if key not in directory or (directory[key].archived and key not in kept):
            raise _not_found(target.kind.value)
    if rule.kind is RuleKind.FIXED_LESSON:
        await _check_fixed_lesson(db, organization_id, rule)
    return directory


async def _check_fixed_lesson(db: AsyncSession, organization_id: int, rule: SchoolRule) -> None:
    """The lesson must exist, and a slot of the class grid on a day of the rule must fit."""
    (class_id,) = rule.ids(TargetKind.CLASS)
    query = select(CurricularAssignment.id).where(
        CurricularAssignment.organization_id == organization_id,
        CurricularAssignment.class_id == class_id,
        CurricularAssignment.teacher_id.in_(rule.ids(TargetKind.TEACHER)),
    )
    if subjects := rule.ids(TargetKind.SUBJECT):
        query = query.where(CurricularAssignment.subject_id.in_(subjects))
    if await db.scalar(query.limit(1)) is None:
        raise _refused("ASSIGNMENT_REQUIRED")
    place = next(iter(rule.ids(TargetKind.BUILDING)), None)
    if place is not None:
        room = select(models.Room.id).where(
            models.Room.organization_id == organization_id,
            models.Room.building_id == place,
            models.Room.is_archived.is_(False),
        )
        if await db.scalar(room.limit(1)) is None:
            raise _refused("PLACE_WITHOUT_ROOM")
    calendar = await _rule_calendar(db, organization_id, await school_today(db, organization_id))
    # Without a configured grid there is nothing to compare: the preflight reports it.
    if calendar is None:
        return
    buildings = await _class_grid_buildings(db, organization_id, class_id)
    weekdays = {day.weekday() for day in rule.dates} or set(rule.weekdays) or set(range(7))
    # A place with its own grid gives its own hours (S20).
    if place is not None and None in buildings and len(buildings) > 1:
        own = {row.id for row in await _load_buildings(db, organization_id) if row.has_own_grid}
        if place in own:
            buildings = {None, place}
    if not any(
        slot.building_id in buildings
        and slot.day_of_week in weekdays
        and rule.start_time <= slot.start_local
        and slot.end_local <= rule.end_time
        for slot in calendar.grid_slots
    ):
        raise _refused("NO_SLOT")


async def _class_grid_buildings(
    db: AsyncSession, organization_id: int, class_id: int
) -> set[int | None]:
    """Every grid the class follows on some day; ``None`` is the single-building grid."""
    buildings = {row.id: row for row in await _load_buildings(db, organization_id)}
    if len(buildings) <= 1:
        return {None}
    home = await db.scalar(
        select(models.Class.building_id).where(
            models.Class.organization_id == organization_id, models.Class.id == class_id
        )
    )
    day_rules = await load_class_building_days(db, organization_id)
    followed = {home, *(row.building_id for row in day_rules if row.class_id == class_id)}
    with_grid = {key for key, row in buildings.items() if row.has_own_grid}
    # A venue without its own grid uses the grid of the home building (F3-D05).
    return {None, *(key if key in with_grid else home for key in followed)}


# ------------------------------------------------------------------ changes


def _stored_fields(rule: SchoolRule) -> dict:
    return {
        "kind": rule.kind.value,
        "strength": rule.strength.value,
        "status": rule.status.value,
        "starts_on": rule.starts_on,
        "ends_on": rule.ends_on,
        "weekdays": list(rule.weekdays) or None,
        "dates": list(rule.dates) or None,
        "repeat_weeks": rule.repeat_weeks,
        "repeat_anchor": rule.repeat_anchor,
        "start_time": rule.start_time,
        "end_time": rule.end_time,
        "params": dict(rule.params),
        "target_count": rule.target_count,
    }


def _target_rows(organization_id: int, rule: SchoolRule) -> list[models.SchoolRuleTarget]:
    return [
        models.SchoolRuleTarget(
            organization_id=organization_id,
            role=target.role.value,
            **{f"{target.kind.value}_id": target.id},
        )
        for target in rule.targets
    ]


async def _record(
    db: AsyncSession,
    organization_id: int,
    rule_id: int,
    operation: models.SchedulerStateChangeOperation,
    *,
    before: SchoolRule | None,
    after: SchoolRule | None,
    changed_by_membership_id: int | None,
) -> None:
    """The engine sees a change only when the rule was or becomes effectively active."""
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="school_rule",
        entity_id=rule_id,
        operation=operation,
        before=None if before is None else asdict(before),
        after=None if after is None else asdict(after),
        changed_by_membership_id=changed_by_membership_id,
        active_resource=any(
            effective_status(rule) is RuleStatus.ACTIVE for rule in (before, after) if rule
        ),
    )


async def create_rule(
    db: AsyncSession,
    organization_id: int,
    data: schemas.SchoolRuleCreate,
    *,
    changed_by_membership_id: int,
) -> schemas.SchoolRuleDetail:
    rule = data.to_rule()
    await _check_targets(db, organization_id, rule)
    await _check_engine(db, organization_id, rule)
    row = models.SchoolRule(
        organization_id=organization_id,
        created_by_membership_id=changed_by_membership_id,
        targets=_target_rows(organization_id, rule),
        **_stored_fields(rule),
    )
    db.add(row)
    await db.flush()
    await _record(
        db,
        organization_id,
        row.id,
        models.SchedulerStateChangeOperation.CREATE,
        before=None,
        after=replace(rule, id=row.id),
        changed_by_membership_id=changed_by_membership_id,
    )
    return (await _reads(db, organization_id, [await _row(db, organization_id, row.id)]))[0]


async def replace_rule(
    db: AsyncSession,
    organization_id: int,
    rule_id: int,
    data: schemas.SchoolRuleUpdate,
    *,
    changed_by_membership_id: int,
) -> schemas.SchoolRuleDetail:
    row = await _row(db, organization_id, rule_id, for_update=True)
    old = school_rule_from_row(row)
    new = replace(data.to_rule(), id=rule_id)
    await _check_targets(db, organization_id, new, old)
    await _check_engine(db, organization_id, new)
    # Delete the old targets first: the unit of work would insert a kept one before.
    row.targets.clear()
    await db.flush()
    for name, value in _stored_fields(new).items():
        setattr(row, name, value)
    row.targets.extend(_target_rows(organization_id, new))
    await db.flush()
    await _record(
        db,
        organization_id,
        rule_id,
        models.SchedulerStateChangeOperation.UPDATE,
        before=old,
        after=new,
        changed_by_membership_id=changed_by_membership_id,
    )
    return (await _reads(db, organization_id, [await _row(db, organization_id, rule_id)]))[0]


async def set_rule_status(
    db: AsyncSession,
    organization_id: int,
    rule_id: int,
    status: RuleStatus,
    *,
    changed_by_membership_id: int,
) -> schemas.SchoolRuleDetail:
    """Turning on validates the rule as it is now; turning off always works."""
    row = await _row(db, organization_id, rule_id, for_update=True)
    old = school_rule_from_row(row)
    new = replace(old, status=status)
    if status is RuleStatus.ACTIVE:
        if len(old.targets) < old.target_count:
            raise _refused("TARGETS_MISSING")
        try:
            validate_rule(new)
        except SchoolRuleError as exc:
            raise _refused(exc.code) from exc
        await _check_engine(db, organization_id, new)
        # The school may have changed since the rule was saved.
        await _check_targets(db, organization_id, new, old)
    row.status = status.value
    await db.flush()
    await _record(
        db,
        organization_id,
        rule_id,
        models.SchedulerStateChangeOperation.UPDATE,
        before=old,
        after=new,
        changed_by_membership_id=changed_by_membership_id,
    )
    return (await _reads(db, organization_id, [await _row(db, organization_id, rule_id)]))[0]


async def delete_rule(
    db: AsyncSession,
    organization_id: int,
    rule_id: int,
    *,
    changed_by_membership_id: int,
) -> None:
    row = await _row(db, organization_id, rule_id, for_update=True)
    old = school_rule_from_row(row)
    await db.delete(row)
    await db.flush()
    await _record(
        db,
        organization_id,
        rule_id,
        models.SchedulerStateChangeOperation.DELETE,
        before=old,
        after=None,
        changed_by_membership_id=changed_by_membership_id,
    )


# ------------------------------------------------------------------ preview


async def _rule_calendar(db: AsyncSession, organization_id: int, today: date):
    """The school calendar with every school day up to the hard end, or None without one."""
    year = await SchedulerStateService(db).get_active_school_year(organization_id)
    if year is None:
        return None
    buildings = await _load_buildings(db, organization_id)
    try:
        return await _load_calendar(
            db,
            organization_id,
            year,
            strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
            school_today=today,
            buildings=buildings,
            legacy_buildings=len(buildings) <= 1,
        )
    except SnapshotConfigurationError:
        # Without a configured grid there are no lessons to contradict; the
        # preflight reports the configuration itself.
        return None


def _teaching_days(calendar, today: date) -> tuple[TeachingDay, ...]:
    """Real lesson intervals per building, in whole weeks from the current one."""
    if calendar is None:
        return ()
    monday = today - timedelta(days=today.weekday())
    days = []
    for day, periods in calendar.periods_by_date.items():
        if day < monday:
            continue
        intervals: dict[int | None, set] = defaultdict(set)
        for period in periods:
            # A school with one building crosses each date with every weekday's slots.
            slot = (period.building_id, day.weekday(), period.start_local, period.end_local)
            if slot in calendar.timeslots_by_signature:
                intervals[period.building_id].add((period.start_local, period.end_local))
        days.append(
            TeachingDay(day, {key: tuple(sorted(value)) for key, value in intervals.items()})
        )
    return tuple(days)


async def _published_lessons(
    db: AsyncSession, organization_id: int, since_utc: datetime
) -> tuple[list[_PublishedLesson], str]:
    year = await SchedulerStateService(db).get_active_school_year(organization_id)
    if year is None:
        return [], "UTC"
    rows = await db.execute(
        select(SchedulerLessonV1, CurricularAssignment.class_id, CurricularAssignment.subject_id)
        .join(
            SchedulerVersionV1,
            and_(
                SchedulerVersionV1.id == SchedulerLessonV1.version_id,
                SchedulerVersionV1.organization_id == organization_id,
            ),
        )
        .join(
            CurricularAssignment,
            and_(
                CurricularAssignment.id == SchedulerLessonV1.assignment_id,
                CurricularAssignment.organization_id == organization_id,
            ),
        )
        .outerjoin(
            SchedulerLessonLogV1,
            and_(
                SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.id,
                SchedulerLessonLogV1.organization_id == organization_id,
            ),
        )
        .where(
            SchedulerLessonV1.organization_id == organization_id,
            SchedulerLessonV1.school_year_id == year.id,
            SchedulerVersionV1.status == "ACTIVE",
            SchedulerLessonV1.starts_at > since_utc,
            SchedulerLessonLogV1.withdrawn_at.is_(None),
        )
    )
    zone = ZoneInfo(year.timezone)
    slice_rows = await db.execute(
        select(SchedulerLessonV1.stable_key, SchedulerLessonSliceV1.module_id)
        .join(
            SchedulerLessonSliceV1,
            and_(
                SchedulerLessonSliceV1.organization_id == organization_id,
                SchedulerLessonSliceV1.school_year_id == year.id,
                SchedulerLessonSliceV1.lesson_id == SchedulerLessonV1.id,
            ),
        )
        .join(
            SchedulerVersionV1,
            and_(
                SchedulerVersionV1.id == SchedulerLessonV1.version_id,
                SchedulerVersionV1.organization_id == organization_id,
            ),
        )
        .outerjoin(
            SchedulerLessonLogV1,
            and_(
                SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.id,
                SchedulerLessonLogV1.organization_id == organization_id,
            ),
        )
        .where(
            SchedulerLessonV1.organization_id == organization_id,
            SchedulerLessonV1.school_year_id == year.id,
            SchedulerVersionV1.status == "ACTIVE",
            SchedulerLessonV1.starts_at > since_utc,
            SchedulerLessonLogV1.withdrawn_at.is_(None),
        )
    )
    modules_by_key: dict[str, set[int]] = defaultdict(set)
    for stable_key, module_id in slice_rows.all():
        modules_by_key[stable_key].add(module_id)
    lessons = [
        _PublishedLesson(
            normalize_period(
                lesson.school_date,
                lesson.starts_at.astimezone(zone).time(),
                lesson.ends_at.astimezone(zone).time(),
                year.timezone,
            ),
            lesson.teacher_id,
            lesson.room_id,
            class_id,
            subject_id,
            lesson.stable_key,
            frozenset(modules_by_key.get(lesson.stable_key, ())),
        )
        for lesson, class_id, subject_id in rows.all()
    ]
    return lessons, year.timezone


async def _building_on(db: AsyncSession, organization_id: int) -> BuildingOn:
    """The building of a class on a date, as the translation knows it."""
    day_rules = await load_class_building_days(db, organization_id)
    class_buildings = dict(
        (
            await db.execute(
                select(models.Class.id, models.Class.building_id).where(
                    models.Class.organization_id == organization_id
                )
            )
        ).all()
    )
    return partial(building_of_class_on, day_rules, class_buildings)


async def _window_building_on(
    db: AsyncSession, organization_id: int, rules: Sequence[SchoolRule]
) -> BuildingOn | None:
    """Loaded only when a window of a building may close a fixed lesson."""
    windows_of_buildings = any(
        rule.kind is RuleKind.SUBJECT_WINDOW and rule.ids(TargetKind.BUILDING) for rule in rules
    )
    if windows_of_buildings and any(rule.kind is RuleKind.FIXED_LESSON for rule in rules):
        return await _building_on(db, organization_id)
    return None


async def _window_taught(
    db: AsyncSession, organization_id: int, rules: Sequence[SchoolRule]
) -> tuple[TaughtLesson, ...]:
    """What each teacher gives each class; loaded only when a window may close a fixed lesson."""
    kinds = {rule.kind for rule in rules}
    if not {RuleKind.FIXED_LESSON, RuleKind.SUBJECT_WINDOW} <= kinds:
        return ()
    year = await SchedulerStateService(db).get_active_school_year(organization_id)
    if year is None:
        return ()
    rows = await db.execute(
        select(
            CurricularAssignment.teacher_id,
            CurricularAssignment.subject_id,
            CurricularAssignment.class_id,
        ).where(
            CurricularAssignment.organization_id == organization_id,
            CurricularAssignment.school_year_id == year.id,
        )
    )
    # ponytail: a subject joined in some modules counts as joined in all of them, so a
    # window of the other class may warn although a separate module could take the hour.
    joint = {
        (class_id, group.subject_id): group.class_ids
        for group in await load_joint_groups(db, organization_id)
        for class_id in group.class_ids
    }
    return tuple(
        TaughtLesson(teacher, subject, joint.get((class_id, subject), frozenset({class_id})))
        for teacher, subject, class_id in rows
    )


async def _affected_lessons(db: AsyncSession, organization_id: int, rule: SchoolRule) -> int:
    """Future published lessons against one rule, decided by the engine translation."""
    now_utc = datetime.now(UTC)
    lessons, timezone_name = await _published_lessons(db, organization_id, now_utc)
    if not lessons:
        return 0
    buildings = await _load_buildings(db, organization_id)
    building_on = await _building_on(db, organization_id)
    # One scope row per teacher, subject and class, taken from the lessons themselves.
    scopes: dict[tuple[int, int, int], LessonScope] = {}
    for lesson in lessons:
        key = (lesson.teacher_id, lesson.subject_id, lesson.class_id)
        scopes.setdefault(
            key, LessonScope(len(scopes), lesson.teacher_id, lesson.subject_id, (lesson.class_id,))
        )
    dates = tuple(sorted({lesson.period.school_date for lesson in lessons}))
    effects = translate_rules(
        (rule,),
        RuleScope(
            timezone_name=timezone_name,
            dates=dates,
            assignments=tuple(scopes.values()),
            building_on=building_on,
            has_buildings=len(buildings) > 1,
        ),
    )
    unavailable = defaultdict(list)
    for row in effects.unavailable:
        unavailable[row.period.school_date].append(row)
    released, on_new_day = set(), []
    for lesson in lessons:
        day = lesson.period.school_date
        if is_released_from_window(
            lesson,
            scopes[(lesson.teacher_id, lesson.subject_id, lesson.class_id)],
            now_utc=now_utc,
            protected_dates=frozenset(dates),
            blocked_dates=frozenset(),
            class_blocked_dates={},
            unavailable=unavailable[day],
            school_rules=effects.school_rules,
            module_ids=lesson.module_ids,
        ):
            released.add(lesson.stable_key)
            continue
        building_id = building_on(lesson.class_id, day) if len(buildings) > 1 else None
        source = effects.swapped_days.get(
            (lesson.teacher_id, day, building_id),
            effects.swapped_days.get((lesson.teacher_id, day, None)),
        )
        if source is not None:
            on_new_day.append((lesson, source))
    # A joint lesson is one lesson, however many of its class rows are against the rule.
    return len(released | await _outside_swapped_marks(db, organization_id, on_new_day))


async def _outside_swapped_marks(
    db: AsyncSession,
    organization_id: int,
    lessons: Sequence[tuple[_PublishedLesson, date]],
) -> set[str]:
    """Lessons on the new day of a swap that the marks of the old day do not allow."""
    if not lessons:
        return set()
    teacher_ids = {lesson.teacher_id for lesson, _source in lessons}
    alternation_starts = dict(
        (
            await db.execute(
                select(models.Teacher.id, models.Teacher.availability_alternation_start).where(
                    models.Teacher.organization_id == organization_id,
                    models.Teacher.id.in_(teacher_ids),
                    models.Teacher.availability_submitted.is_(True),
                )
            )
        ).all()
    )
    marks = set(
        (
            await db.execute(
                select(
                    models.Availability.teacher_id,
                    models.Availability.timeslot_id,
                    models.Availability.week,
                ).where(
                    models.Availability.organization_id == organization_id,
                    models.Availability.teacher_id.in_(teacher_ids),
                )
            )
        ).all()
    )
    grids: dict[tuple[int, date], dict] = {}
    refused = set()
    for lesson, source in lessons:
        # A teacher who did not deliver availability is free on any day.
        if lesson.teacher_id not in alternation_starts:
            continue
        key = (lesson.class_id, lesson.period.school_date)
        if key not in grids:
            grids[key] = await operations.class_grid_timeslot_ids(db, organization_id, *key)
        timeslot_id = grids[key].get(
            (source.weekday(), lesson.period.start_local, lesson.period.end_local)
        )
        week = alternation_week(source, alternation_starts[lesson.teacher_id])
        if (lesson.teacher_id, timeslot_id, week) not in marks:
            refused.add(lesson.stable_key)
    return refused


def _teacher_limits(
    rule: SchoolRule, calendar, dates: Sequence[date]
) -> tuple[TeacherWeekLimit, ...]:
    """The weekly limits of one rule over these school days, as the engine translates them."""
    # The same lesson length the generation snapshot hands to the translation.
    lengths = Counter(
        period.duration_minutes for rows in calendar.periods_by_date.values() for period in rows
    )
    effects = translate_rules(
        [rule],
        RuleScope(
            timezone_name="UTC",
            dates=tuple(dates),
            assignments=(),
            building_on=lambda class_id, day: None,
            has_buildings=False,
            lesson_minutes=lengths.most_common(1)[0][0] if lengths else 60,
        ),
    )
    return effects.school_rules.teacher_limits if effects.school_rules else ()


def _incomplete_weeks(
    rule: SchoolRule, calendar, days: tuple[TeachingDay, ...]
) -> list[schemas.SchoolRuleWeekRead]:
    """What a proportional rule asks in each shorter week (W13)."""
    if rule.kind is not RuleKind.TEACHER_HOURS or not rule.params.get("proportional") or not days:
        return []
    limits = _teacher_limits(rule, calendar, [day.day for day in days])
    full_week = len(rule.weekdays) or 5
    return [
        schemas.SchoolRuleWeekRead(
            week_start=limit.days[0] - timedelta(days=limit.days[0].weekday()),
            school_days=len(limit.days),
            min_minutes=limit.min_minutes,
            max_minutes=limit.max_minutes,
        )
        for limit in sorted(limits, key=lambda row: row.days)
        if len(limit.days) < full_week
    ]


async def _lessons_over_a_limit(
    db: AsyncSession, organization_id: int, rule: SchoolRule, calendar, today: date
) -> int:
    """Future published lessons of the weeks where the timetable is above the maximum."""
    if calendar is None:
        return 0
    now_utc = datetime.now(UTC)
    # The whole current week counts towards its total, lessons already given included.
    monday = today - timedelta(days=today.weekday())
    rows, _ = await _published_lessons(db, organization_id, datetime.combine(monday, time(), UTC))
    # A joint lesson is one lesson for all its classes.
    lessons: dict[str, tuple[_PublishedLesson, set[int]]] = {}
    for row in rows:
        lessons.setdefault(row.stable_key, (row, set()))[1].add(row.class_id)
    weeks = TeacherWeeks(_teacher_limits(rule, calendar, sorted(calendar.periods_by_date)))
    for lesson, class_ids in lessons.values():
        weeks.add(
            lesson.teacher_id,
            class_ids,
            lesson.period.school_date,
            lesson.period.duration_minutes,
        )
    affected: set[str] = set()
    for index, limit in enumerate(weeks.limits):
        above = (limit.max_minutes is not None and weeks.minutes(index) > limit.max_minutes) or (
            limit.max_days is not None and len(weeks.days(index)) > limit.max_days
        )
        if above:
            affected |= {
                key
                for key, (lesson, class_ids) in lessons.items()
                if lesson.teacher_id == limit.teacher_id
                and lesson.period.school_date in limit.days
                and limit.counts(class_ids)
                and lesson.period.start_utc > now_utc
            }
    return len(affected)


async def preview_rule(
    db: AsyncSession, organization_id: int, data: schemas.SchoolRulePreviewRequest
) -> schemas.SchoolRulePreviewRead:
    """What saving this rule would mean. Writes nothing."""
    existing = (
        None
        if data.rule_id is None
        else school_rule_from_row(await _row(db, organization_id, data.rule_id))
    )
    candidate = replace(data.to_rule(), id=data.rule_id)
    await _check_targets(db, organization_id, candidate, existing)
    await _check_engine(db, organization_id, candidate)
    # An off rule is shown as if it were on: that is what the school wants to know.
    active = replace(candidate, status=RuleStatus.ACTIVE)
    others = [
        school_rule_from_row(row)
        for row in await _rows(db, organization_id)
        if row.id != data.rule_id
    ]
    directory = await load_target_directory(db, organization_id, [active, *others])
    today = await school_today(db, organization_id)
    calendar = await _rule_calendar(db, organization_id, today)
    days = _teaching_days(calendar, today)
    conflicts = [
        schemas.SchoolRuleConflictRead(
            rule_id=first.id,
            sentence=_sentence(first, directory),
            other_rule_id=second.id,
            other_sentence=_sentence(second, directory),
        )
        for first, second in rule_conflicts(
            [*others, active],
            days,
            since=today,
            building_on=await _window_building_on(db, organization_id, [*others, active]),
            taught=await _window_taught(db, organization_id, [*others, active]),
        )
        if first is active or second is active
    ]
    if active.kind in (RuleKind.TEACHER_HOURS, RuleKind.TEACHER_DAYS):
        affected = await _lessons_over_a_limit(db, organization_id, active, calendar, today)
    else:
        affected = await _affected_lessons(db, organization_id, active)
    return schemas.SchoolRulePreviewRead(
        sentence=_sentence(active, directory),
        affected_lessons=affected,
        conflicts=conflicts,
        weeks=_incomplete_weeks(active, calendar, days),
    )


# ------------------------------------------------------------------ preflight


def _warning(code: str, message: str, **context: int) -> schemas.PreflightIssue:
    return schemas.PreflightIssue(
        code=code, severity="WARNING", message=message, route=RULES_ROUTE, context=context
    )


async def preflight_warnings(
    db: AsyncSession,
    organization_id: int,
    *,
    rows: Sequence[models.SchoolRule] | None = None,
) -> list[schemas.PreflightIssue]:
    """Contradictions and rules to confirm (F4-R36, F4-R47). Never a blocker."""
    stored_rows = await _rows(db, organization_id) if rows is None else rows
    rules = [school_rule_from_row(row) for row in stored_rows]
    if not rules:
        return []
    today = await school_today(db, organization_id)
    directory = await load_target_directory(db, organization_id, rules)
    issues = []
    conflicting = (RuleKind.TEACHER_HOURS, RuleKind.SWAP_DAY, RuleKind.FIXED_LESSON)
    if any(rule.kind in conflicting for rule in rules):
        days = _teaching_days(await _rule_calendar(db, organization_id, today), today)
        building_on = await _window_building_on(db, organization_id, rules)
        taught = await _window_taught(db, organization_id, rules)
        issues = [
            _warning(
                "RULE_CONFLICT",
                "Duas regras não se conseguem cumprir em conjunto: "
                f"«{_sentence(first, directory)}» e «{_sentence(second, directory)}».",
                rule_id=first.id,
                other_rule_id=second.id,
            )
            for first, second in rule_conflicts(
                rules, days, since=today, building_on=building_on, taught=taught
            )
        ]
    for rule in rules:
        if state_on(rule, today) is RuleState.ENDED:
            continue
        status = effective_status(rule)
        if status is RuleStatus.TO_CONFIRM:
            message = "Regra por confirmar, não é aplicada"
        elif status is RuleStatus.ACTIVE and any(
            directory[(target.kind, target.id)].archived for target in rule.targets
        ):
            message = "Regra sobre alguém arquivado ou inativo"
        else:
            continue
        issues.append(
            _warning(
                "RULE_TO_CONFIRM",
                f"{message}: «{_sentence(rule, directory)}».",
                rule_id=rule.id,
            )
        )
    return issues
