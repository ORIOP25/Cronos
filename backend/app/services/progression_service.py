"""Read-only progression service: loads the school state and calls the pure domain."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import partial

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.scheduler.domain.calendar import grid_dates, normalize_period
from app.scheduler.domain.candidate import UnavailableResource, building_of_class_on
from app.scheduler.domain.class_curriculum import ClassModule
from app.scheduler.domain.constraint_policy import SchoolConstraintPolicy
from app.scheduler.domain.progression import (
    ClassInput,
    ClassProgress,
    ModuleInput,
    ModuleProgress,
    ProgressionCalendar,
    ProgressionInput,
    ProgressionResult,
    Slot,
    SubjectInput,
    SubjectProgress,
    TeacherProgress,
    TeacherRef,
    compute_progression,
)
from app.scheduler.infrastructure.class_modules import ClassSubjectModules, load_class_modules
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    SchedulerClassDeadlineAuthorization,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
    SchedulerVersionUnplacedV1,
)
from app.scheduler.infrastructure.progress import load_active_version_id, load_executed_minutes
from app.scheduler.infrastructure.rule_translation import (
    LessonScope,
    RuleScope,
    load_school_rules,
    translate_rules,
)
from app.scheduler.infrastructure.snapshot import (
    _load_blocked_dates,
    _load_buildings,
    _resolve_grid_blocks,
    load_class_building_days,
)
from app.services.availability_matrix_service import blank_slots_by_resource
from app.services.grid_version_service import school_today
from app.services.scheduler_state_service import SchedulerStateService
from app.services.settings_service import get_grid_settings

_ClassSubjectKey = tuple[int, int]  # (class_id, subject_id)


@dataclass(frozen=True)
class _JointIndex:
    link_group: dict[_ClassSubjectKey, int]
    group_pairs: dict[int, frozenset[_ClassSubjectKey]]
    group_modules: dict[int, frozenset[int]]


async def get_progression(
    db: AsyncSession,
    organization_id: int,
    *,
    today: date | None = None,
) -> schemas.ProgressionRead:
    """Return the progression report of the active school year for one school."""
    resolved_today = today or await school_today(db, organization_id)
    year = await SchedulerStateService(db).get_active_school_year(organization_id)
    if year is None:
        return schemas.ProgressionRead(
            school_year_id=None,
            today=resolved_today,
            is_estimate=True,
        )
    year_start = year.start_date.year
    slots = await _load_slots(db, organization_id, resolved_today)
    blocked_dates, class_blocked_dates = await _load_blocked_dates(db, organization_id, year_start)
    slot_ids = {slot.slot_id for slot in slots}
    class_impossible = await blank_slots_by_resource(
        db, organization_id, resource="class", timeslot_ids=slot_ids
    )
    teacher_impossible = await blank_slots_by_resource(
        db, organization_id, resource="teacher", timeslot_ids=slot_ids
    )
    teacher_impossible = _merge_teacher_unavailability(
        teacher_impossible,
        await _teacher_unavailable_timeslots(db, organization_id),
    )
    teachers = await _load_teachers(db, organization_id)
    classes = await _load_classes(db, organization_id, year_start)
    links = await load_class_modules(db, organization_id, year_start=year_start)
    links_by_class = _links_by_class(links, classes)
    selected_by_key = _selected_modules(links_by_class)
    assignment_info, assignments_by_key = await _load_assignments(db, organization_id, year.id)
    executed = await _load_executed(db, organization_id, assignment_info)
    active_version_id = await load_active_version_id(db, organization_id, year.id)
    has_published_version = active_version_id is not None
    scheduled, unplaced, week_given = await _load_published_demand(
        db,
        organization_id,
        year.id,
        active_version_id,
        resolved_today,
        assignment_info,
    )
    authorized_ids = await _authorized_class_ids(db, organization_id, year.id)
    joint = await _load_joint_index(db, organization_id, set(classes))
    module_names = await _load_module_names(db, organization_id)

    class_inputs = tuple(
        _class_input(
            class_row,
            links_by_class.get(class_row.id, ()),
            selected_by_key,
            executed,
            scheduled,
            unplaced,
            assignments_by_key,
            authorized_ids,
            joint,
            classes,
            module_names,
        )
        for class_row in sorted(classes.values(), key=lambda row: row.id)
    )
    class_dated, teacher_dated = await _rule_dated_slots(
        db,
        organization_id,
        year,
        resolved_today,
        teachers=teachers,
        links_by_class=links_by_class,
        class_impossible=class_impossible,
        teacher_impossible=teacher_impossible,
    )
    grid_settings = await get_grid_settings(db, organization_id)
    calendar = ProgressionCalendar(
        class_max_day_minutes=grid_settings.class_max_day_minutes if grid_settings else None,
        class_max_week_minutes=grid_settings.class_max_week_minutes if grid_settings else None,
        class_week_given_minutes=week_given,
        class_dated_slots=class_dated,
        teacher_dated_slots=teacher_dated,
        today=resolved_today,
        start_date=year.start_date,
        preferred_end_date=year.preferred_end_date or year.hard_end_date,
        hard_end_date=year.hard_end_date,
        slots=slots,
        blocked_dates=blocked_dates,
        class_blocked_dates=class_blocked_dates,
        class_impossible_slots=class_impossible,
        teacher_impossible_slots=teacher_impossible,
    )
    result = compute_progression(
        ProgressionInput(
            calendar=calendar,
            teachers=teachers,
            classes=class_inputs,
            has_published_version=has_published_version,
        )
    )
    report = _to_schema(year, resolved_today, has_published_version, result)
    report.class_max_week_minutes = calendar.class_max_week_minutes
    return report


async def _rule_dated_slots(
    db: AsyncSession,
    organization_id: int,
    year: models.SchedulerSchoolYear,
    today: date,
    *,
    teachers: dict[int, TeacherRef],
    links_by_class: dict[int, tuple[ClassSubjectModules, ...]],
    class_impossible: dict[int, frozenset[int]],
    teacher_impossible: dict[int, frozenset[int]],
) -> tuple[dict[tuple[int, date], frozenset[int]], dict[tuple[int, date], frozenset[int]]]:
    """Impossible slots of each class and teacher on the dates the school rules change.

    A slot is lost when the resource is unavailable, or when every lesson it
    could have then is blocked. Without rules both results are empty.
    """
    rules = await load_school_rules(db, organization_id)
    if not rules:
        return {}, {}
    blocks = await _resolve_grid_blocks(
        db, organization_id, school_today=today, pinned_version_id=None
    )
    dates = tuple(
        grid_dates(
            max(today, year.start_date), year.hard_end_date, {row.day_of_week for row in blocks}
        )
    )
    # What each teacher and class teaches, plus one bare row each so that the
    # translation also answers for the resource itself.
    lessons = sorted(
        {
            (module.teacher_id, link.subject_id, class_id)
            for class_id, links in links_by_class.items()
            for link in links
            for module in link.selected
            if module.teacher_id is not None
        }
    )
    scopes = [
        LessonScope(index, teacher_id, subject_id, (class_id,))
        for index, (teacher_id, subject_id, class_id) in enumerate(lessons)
    ]
    bare = [LessonScope(-1, teacher_id, None, ()) for teacher_id in teachers]
    bare += [LessonScope(-1, 0, None, (class_id,)) for class_id in links_by_class]
    buildings = await _load_buildings(db, organization_id)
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
    effects = translate_rules(
        rules,
        RuleScope(
            timezone_name=year.timezone,
            dates=dates,
            assignments=(*scopes, *bare),
            building_on=partial(building_of_class_on, day_rules, class_buildings),
            has_buildings=len(buildings) > 1,
        ),
    )
    unavailable = defaultdict(list)
    for row in effects.unavailable:
        unavailable[(row.resource_type, row.resource_id, row.period.school_date)].append(row)
    # A swap limited to another building says nothing about the marks of this grid.
    grid_building = await _grid_building_id(db, organization_id, blocks, buildings)
    swaps = {
        (teacher_id, day): source
        for (teacher_id, day, building_id), source in effects.swapped_days.items()
        if building_id in (None, grid_building)
    }
    day_slots = defaultdict(list)
    for row in blocks:
        day_slots[row.day_of_week].append(row)

    by_teacher, by_class = defaultdict(list), defaultdict(list)
    for scope in scopes:
        by_teacher[scope.teacher_id].append(scope.assignment_id)
        by_class[scope.class_ids[0]].append(scope.assignment_id)

    class_dated: dict[tuple[int, date], frozenset[int]] = {}
    teacher_dated: dict[tuple[int, date], frozenset[int]] = {}
    for day in dates:
        periods = {
            row.id: normalize_period(day, row.start_time, row.end_time, year.timezone)
            for row in day_slots[day.weekday()]
        }
        for resource_type, weekly, assigned, result in (
            (UnavailableResource.TEACHER, teacher_impossible, by_teacher, teacher_dated),
            (UnavailableResource.CLASS, class_impossible, by_class, class_dated),
        ):
            identities = teachers if result is teacher_dated else links_by_class
            for identity in identities:
                base = weekly.get(identity, frozenset())
                source = swaps.get((identity, day)) if result is teacher_dated else None
                impossible = base
                if source is not None:
                    impossible = _swapped_impossible(day_slots, day, source, base)
                away = unavailable.get((resource_type, identity, day), ())
                lesson_ids = assigned.get(identity, ())
                lost = {
                    slot_id
                    for slot_id, period in periods.items()
                    if any(row.overlaps(period) for row in away)
                    or (
                        lesson_ids
                        and effects.school_rules
                        and all(effects.school_rules.blocks(i, period) for i in lesson_ids)
                    )
                }
                impossible = impossible | lost
                if impossible != base:
                    result[(identity, day)] = impossible
    return class_dated, teacher_dated


async def _grid_building_id(
    db: AsyncSession,
    organization_id: int,
    blocks: list[models.Timeslot],
    buildings: tuple[models.SchoolBuilding, ...],
) -> int | None:
    """Building of the weekly grid in use; blocks without a version are the first one's."""
    version_id = blocks[0].grid_version_id if blocks else None
    if version_id is None:
        return buildings[0].id if buildings else None
    return await db.scalar(
        select(models.GridVersion.building_id).where(
            models.GridVersion.organization_id == organization_id,
            models.GridVersion.id == version_id,
        )
    )


def _swapped_impossible(day_slots, day: date, source: date, weekly: frozenset[int]):
    """On the new day of a swap the marks of the old day count, hour by hour."""
    marks = {
        (row.start_time, row.end_time): row.id in weekly for row in day_slots[source.weekday()]
    }
    return frozenset(
        row.id
        for row in day_slots[day.weekday()]
        if marks.get((row.start_time, row.end_time), True)
    )


async def _teacher_unavailable_timeslots(
    db: AsyncSession, organization_id: int
) -> frozenset[tuple[int, int]]:
    """Read hard teacher unavailability without the generation configuration checks."""
    rows = (
        await db.scalars(
            select(models.Constraint).where(models.Constraint.organization_id == organization_id)
        )
    ).all()
    parsed = SchoolConstraintPolicy.parse(rows)
    if not parsed.is_valid or parsed.policy is None:
        return frozenset()
    return parsed.policy.teacher_unavailable_timeslots


def _merge_teacher_unavailability(
    base: dict[int, frozenset[int]],
    pairs,
) -> dict[int, frozenset[int]]:
    merged = {teacher_id: set(slots) for teacher_id, slots in base.items()}
    for teacher_id, timeslot_id in pairs:
        merged.setdefault(teacher_id, set()).add(timeslot_id)
    return {teacher_id: frozenset(slots) for teacher_id, slots in merged.items()}


async def _load_slots(
    db: AsyncSession, organization_id: int, school_today: date
) -> tuple[Slot, ...]:
    rows = await _resolve_grid_blocks(
        db,
        organization_id,
        school_today=school_today,
        pinned_version_id=None,
    )
    return tuple(
        Slot(
            slot_id=row.id,
            weekday=row.day_of_week,
            minutes=_minutes_between(row.start_time, row.end_time),
        )
        for row in rows
    )


def _minutes_between(start_time, end_time) -> int:
    start = datetime.combine(date.min, start_time)
    end = datetime.combine(date.min, end_time)
    return int((end - start).total_seconds() // 60)


async def _load_teachers(db: AsyncSession, organization_id: int) -> dict[int, TeacherRef]:
    rows = (
        await db.execute(
            select(
                models.Teacher.id,
                models.OrganizationMembership.organization_display_name,
                models.OrganizationMembership.lifecycle_status,
                models.OrganizationMembership.can_teach,
            )
            .join(
                models.OrganizationMembership,
                and_(
                    models.OrganizationMembership.id == models.Teacher.organization_membership_id,
                    models.OrganizationMembership.organization_id == models.Teacher.organization_id,
                ),
            )
            .where(models.Teacher.organization_id == organization_id)
        )
    ).all()
    return {
        row.id: TeacherRef(
            teacher_id=row.id,
            name=row.organization_display_name,
            active=(
                row.lifecycle_status == models.MembershipLifecycleStatus.active
                and bool(row.can_teach)
            ),
        )
        for row in rows
    }


async def _load_classes(
    db: AsyncSession, organization_id: int, year_start: int
) -> dict[int, models.Class]:
    classes = (
        await db.scalars(
            select(models.Class).where(
                models.Class.organization_id == organization_id,
                models.Class.is_archived.is_(False),
                models.Class.start_year <= year_start,
                models.Class.end_year >= year_start,
            )
        )
    ).all()
    return {row.id: row for row in classes}


def _links_by_class(
    links: dict[_ClassSubjectKey, ClassSubjectModules],
    classes: dict[int, models.Class],
) -> dict[int, tuple[ClassSubjectModules, ...]]:
    grouped: dict[int, list[ClassSubjectModules]] = defaultdict(list)
    for (class_id, _subject_id), link in sorted(links.items()):
        if class_id in classes:
            grouped[class_id].append(link)
    return {
        class_id: tuple(sorted(rows, key=lambda item: (item.subject_name, item.subject_id)))
        for class_id, rows in grouped.items()
    }


def _selected_modules(
    links_by_class: dict[int, tuple[ClassSubjectModules, ...]],
) -> dict[_ClassSubjectKey, tuple[ClassModule, ...]]:
    selected: dict[_ClassSubjectKey, tuple[ClassModule, ...]] = {}
    for class_id, links in links_by_class.items():
        for link in links:
            modules = tuple(module for module in link.modules if module.selected)
            if modules:
                selected[(class_id, link.subject_id)] = modules
    return selected


async def _load_assignments(
    db: AsyncSession, organization_id: int, school_year_id: int
) -> tuple[dict[int, _ClassSubjectKey], dict[_ClassSubjectKey, tuple[int, ...]]]:
    rows = (
        await db.scalars(
            select(CurricularAssignment).where(
                CurricularAssignment.organization_id == organization_id,
                CurricularAssignment.school_year_id == school_year_id,
            )
        )
    ).all()
    assignment_info = {row.id: (row.class_id, row.subject_id) for row in rows}
    grouped: dict[_ClassSubjectKey, list[int]] = defaultdict(list)
    for row in rows:
        grouped[(row.class_id, row.subject_id)].append(row.id)
    return assignment_info, {key: tuple(ids) for key, ids in grouped.items()}


async def _load_executed(
    db: AsyncSession,
    organization_id: int,
    assignment_info: dict[int, _ClassSubjectKey],
) -> dict[_ClassSubjectKey, dict[int, int]]:
    executed = await load_executed_minutes(db, organization_id, sorted(assignment_info))
    by_key: dict[_ClassSubjectKey, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for assignment_id, modules in executed.items():
        key = assignment_info.get(assignment_id)
        if key is None:
            continue
        for module_id, minutes in modules.items():
            by_key[key][module_id] += minutes
    return {key: dict(modules) for key, modules in by_key.items()}


async def _load_published_demand(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    active_version_id: int | None,
    today: date,
    assignment_info: dict[int, _ClassSubjectKey],
) -> tuple[dict[tuple[int, int], int], dict[tuple[int, int, int], int], dict[int, int]]:
    """Planned and unplaced minutes still ahead, and class minutes given this week."""
    if active_version_id is None:
        return {}, {}, {}
    week_given: dict[int, int] = defaultdict(int)
    logs = (
        await db.execute(
            select(
                SchedulerLessonLogV1.lesson_id,
                SchedulerLessonLogV1.status,
                SchedulerLessonLogV1.decision,
            ).where(
                SchedulerLessonLogV1.organization_id == organization_id,
                SchedulerLessonLogV1.school_year_id == school_year_id,
                SchedulerLessonLogV1.withdrawn_at.is_(None),
                SchedulerLessonLogV1.status.in_(("COMPLETED", "OCCURRENCE")),
            )
        )
    ).all()
    logged_lesson_ids = {lesson_id for lesson_id, _, _ in logs}
    missed_lesson_ids = {
        lesson_id
        for lesson_id, status, decision in logs
        if status == "OCCURRENCE" and decision not in ("GIVEN", "SUBSTITUTED")
    }
    scheduled: dict[tuple[int, int], int] = defaultdict(int)
    lesson_rows = (
        await db.execute(
            select(
                SchedulerLessonV1.id,
                SchedulerLessonV1.assignment_id,
                SchedulerLessonV1.source_lesson_id,
                SchedulerLessonSliceV1.module_id,
                SchedulerLessonSliceV1.minutes,
                SchedulerLessonV1.school_date,
            )
            .join(
                SchedulerLessonSliceV1,
                and_(
                    SchedulerLessonSliceV1.organization_id == SchedulerLessonV1.organization_id,
                    SchedulerLessonSliceV1.school_year_id == SchedulerLessonV1.school_year_id,
                    SchedulerLessonSliceV1.lesson_id == SchedulerLessonV1.id,
                ),
            )
            .where(
                SchedulerLessonV1.organization_id == organization_id,
                SchedulerLessonV1.school_year_id == school_year_id,
                SchedulerLessonV1.version_id == active_version_id,
                SchedulerLessonV1.school_date >= today - timedelta(days=today.weekday()),
            )
        )
    ).all()
    for lesson_id, assignment_id, source_lesson_id, module_id, minutes, day in lesson_rows:
        identities = {lesson_id, source_lesson_id}
        if day < today or identities & logged_lesson_ids:
            key = assignment_info.get(assignment_id)
            missed = identities & missed_lesson_ids
            if key is not None and not missed and day.isocalendar()[:2] == today.isocalendar()[:2]:
                week_given[key[0]] += minutes
            continue
        scheduled[(assignment_id, module_id)] += minutes

    unplaced: dict[tuple[int, int, int], int] = defaultdict(int)
    unplaced_rows = (
        await db.execute(
            select(
                SchedulerVersionUnplacedV1.assignment_id,
                SchedulerVersionUnplacedV1.module_id,
                SchedulerVersionUnplacedV1.unplaced_minutes,
            ).where(
                SchedulerVersionUnplacedV1.organization_id == organization_id,
                SchedulerVersionUnplacedV1.school_year_id == school_year_id,
                SchedulerVersionUnplacedV1.version_id == active_version_id,
            )
        )
    ).all()
    for assignment_id, module_id, minutes in unplaced_rows:
        key = assignment_info.get(assignment_id)
        if key is None:
            continue
        unplaced[(key[0], key[1], module_id)] += minutes
    return dict(scheduled), dict(unplaced), dict(week_given)


async def _authorized_class_ids(
    db: AsyncSession, organization_id: int, school_year_id: int
) -> frozenset[int]:
    return frozenset(
        (
            await db.scalars(
                select(SchedulerClassDeadlineAuthorization.class_id).where(
                    SchedulerClassDeadlineAuthorization.organization_id == organization_id,
                    SchedulerClassDeadlineAuthorization.school_year_id == school_year_id,
                )
            )
        ).all()
    )


async def _load_joint_index(
    db: AsyncSession,
    organization_id: int,
    class_ids: set[int],
) -> _JointIndex:
    groups = (
        await db.execute(
            select(models.JointLessonGroup.id, models.JointLessonGroup.subject_id).where(
                models.JointLessonGroup.organization_id == organization_id
            )
        )
    ).all()
    if not groups:
        return _JointIndex({}, {}, {})
    group_subjects = {group_id: subject_id for group_id, subject_id in groups}
    group_ids = sorted(group_subjects)
    member_rows = (
        await db.execute(
            select(
                models.joint_lesson_group_member.c.group_id,
                models.ClassSubjectLink.class_id,
                models.ClassSubjectLink.subject_id,
            )
            .join(
                models.ClassSubjectLink,
                and_(
                    models.ClassSubjectLink.organization_id
                    == models.joint_lesson_group_member.c.organization_id,
                    models.ClassSubjectLink.id
                    == models.joint_lesson_group_member.c.class_subject_link_id,
                ),
            )
            .where(
                models.joint_lesson_group_member.c.organization_id == organization_id,
                models.joint_lesson_group_member.c.group_id.in_(group_ids),
            )
        )
    ).all()
    pairs: dict[int, set[_ClassSubjectKey]] = defaultdict(set)
    for group_id, class_id, subject_id in member_rows:
        if class_id in class_ids and group_subjects.get(group_id) == subject_id:
            pairs[group_id].add((class_id, subject_id))
    module_rows = (
        await db.execute(
            select(
                models.joint_lesson_group_module.c.group_id,
                models.joint_lesson_group_module.c.module_id,
            ).where(
                models.joint_lesson_group_module.c.organization_id == organization_id,
                models.joint_lesson_group_module.c.group_id.in_(group_ids),
            )
        )
    ).all()
    group_modules: dict[int, set[int]] = defaultdict(set)
    for group_id, module_id in module_rows:
        group_modules[group_id].add(module_id)
    link_group: dict[_ClassSubjectKey, int] = {}
    for group_id, group_pairs in pairs.items():
        for pair in group_pairs:
            link_group[pair] = group_id
    return _JointIndex(
        link_group=link_group,
        group_pairs={group_id: frozenset(rows) for group_id, rows in pairs.items()},
        group_modules={group_id: frozenset(rows) for group_id, rows in group_modules.items()},
    )


async def _load_module_names(db: AsyncSession, organization_id: int) -> dict[int, str]:
    rows = (
        await db.execute(
            select(models.Module.id, models.Module.name).where(
                models.Module.organization_id == organization_id
            )
        )
    ).all()
    return {module_id: name for module_id, name in rows}


def _class_input(
    class_row: models.Class,
    links: tuple[ClassSubjectModules, ...],
    selected_by_key: dict[_ClassSubjectKey, tuple[ClassModule, ...]],
    executed: dict[_ClassSubjectKey, dict[int, int]],
    scheduled: dict[tuple[int, int], int],
    unplaced: dict[tuple[int, int, int], int],
    assignments_by_key: dict[_ClassSubjectKey, tuple[int, ...]],
    authorized_ids: frozenset[int],
    joint: _JointIndex,
    classes_by_id: dict[int, models.Class],
    module_names: dict[int, str],
) -> ClassInput:
    subjects: list[SubjectInput] = []
    for link in links:
        key = (class_row.id, link.subject_id)
        modules = sorted(
            selected_by_key.get(key, ()),
            key=lambda module: (module.order, module.module_id),
        )
        if not modules:
            continue
        subject_modules = tuple(
            _module_input(
                module,
                key,
                executed,
                scheduled,
                unplaced,
                assignments_by_key,
                joint,
                selected_by_key,
                classes_by_id,
                module_names,
            )
            for module in modules
        )
        subjects.append(SubjectInput(link.subject_id, link.subject_name, subject_modules))
    return ClassInput(
        class_id=class_row.id,
        name=class_row.name,
        course_id=class_row.course_id,
        subjects=tuple(subjects),
        deadline_authorized=class_row.id in authorized_ids,
    )


def _module_input(
    module: ClassModule,
    key: _ClassSubjectKey,
    executed: dict[_ClassSubjectKey, dict[int, int]],
    scheduled: dict[tuple[int, int], int],
    unplaced: dict[tuple[int, int, int], int],
    assignments_by_key: dict[_ClassSubjectKey, tuple[int, ...]],
    joint: _JointIndex,
    selected_by_key: dict[_ClassSubjectKey, tuple[ClassModule, ...]],
    classes_by_id: dict[int, models.Class],
    module_names: dict[int, str],
) -> ModuleInput:
    joint_key, member_ids = _joint_unit(module, key, joint, selected_by_key, classes_by_id)
    assignment_ids = assignments_by_key.get(key, ())
    return ModuleInput(
        module_id=module.module_id,
        name=module_names.get(module.module_id, str(module.module_id)),
        order=module.order,
        teacher_id=module.teacher_id,
        required_minutes=module.required_minutes,
        executed_minutes=executed.get(key, {}).get(module.module_id, 0),
        scheduled_minutes=sum(
            scheduled.get((assignment_id, module.module_id), 0) for assignment_id in assignment_ids
        ),
        unplaced_minutes=unplaced.get((key[0], key[1], module.module_id), 0),
        joint_unit_key=joint_key,
        joint_class_ids=member_ids,
    )


def _joint_unit(
    module: ClassModule,
    key: _ClassSubjectKey,
    joint: _JointIndex,
    selected_by_key: dict[_ClassSubjectKey, tuple[ClassModule, ...]],
    classes_by_id: dict[int, models.Class],
) -> tuple[str | None, tuple[int, ...]]:
    group_id = joint.link_group.get(key)
    if group_id is None or module.module_id not in joint.group_modules.get(group_id, frozenset()):
        return None, ()
    member_ids = tuple(
        sorted(
            class_id
            for class_id, subject_id in joint.group_pairs.get(group_id, frozenset())
            if class_id in classes_by_id
            and any(
                candidate.module_id == module.module_id
                and candidate.teacher_id == module.teacher_id
                for candidate in selected_by_key.get((class_id, subject_id), ())
            )
        )
    )
    if len(member_ids) < 2:
        return None, ()
    return f"group:{group_id}", member_ids


def _to_schema(
    year: models.SchedulerSchoolYear,
    today: date,
    has_published_version: bool,
    result: ProgressionResult,
) -> schemas.ProgressionRead:
    return schemas.ProgressionRead(
        school_year_id=year.id,
        today=today,
        preferred_end_date=year.preferred_end_date,
        hard_end_date=year.hard_end_date,
        is_estimate=not has_published_version,
        classes=[_class_read(item) for item in result.classes],
        teachers=[_teacher_read(item) for item in result.teachers],
    )


def _class_read(item: ClassProgress) -> schemas.ProgressionClassRead:
    return schemas.ProgressionClassRead(
        class_id=item.class_id,
        class_name=item.class_name,
        course_id=item.course_id,
        risk_status=item.risk_status,
        risk_causes=list(item.risk_causes),
        deadline_authorized=item.deadline_authorized,
        no_school_days=item.no_school_days,
        above_35_hours=item.above_35_hours,
        total_minutes=item.total_minutes,
        executed_minutes=item.executed_minutes,
        remaining_minutes=item.remaining_minutes,
        scheduled_minutes=item.scheduled_minutes,
        missing_minutes=item.missing_minutes,
        unplaced_minutes=item.unplaced_minutes,
        school_days_left=item.school_days_left,
        weeks_left=item.weeks_left,
        required_weekly_hours=item.required_weekly_hours,
        subjects=[_subject_read(subject) for subject in item.subjects],
    )


def _subject_read(item: SubjectProgress) -> schemas.ProgressionSubjectRead:
    return schemas.ProgressionSubjectRead(
        subject_id=item.subject_id,
        subject_name=item.subject_name,
        total_minutes=item.total_minutes,
        executed_minutes=item.executed_minutes,
        remaining_minutes=item.remaining_minutes,
        scheduled_minutes=item.scheduled_minutes,
        missing_minutes=item.missing_minutes,
        unplaced_minutes=item.unplaced_minutes,
        modules=[_module_read(module) for module in item.modules],
    )


def _module_read(item: ModuleProgress) -> schemas.ProgressionModuleRead:
    return schemas.ProgressionModuleRead(
        module_id=item.module_id,
        module_name=item.module_name,
        order=item.order,
        teacher_id=item.teacher_id,
        teacher_name=item.teacher_name,
        teacher_active=item.teacher_active,
        total_minutes=item.total_minutes,
        executed_minutes=item.executed_minutes,
        remaining_minutes=item.remaining_minutes,
        scheduled_minutes=item.scheduled_minutes,
        missing_minutes=item.missing_minutes,
        unplaced_minutes=item.unplaced_minutes,
    )


def _teacher_read(item: TeacherProgress) -> schemas.ProgressionTeacherRead:
    return schemas.ProgressionTeacherRead(
        teacher_id=item.teacher_id,
        teacher_name=item.teacher_name,
        total_minutes=item.total_minutes,
        executed_minutes=item.executed_minutes,
        remaining_minutes=item.remaining_minutes,
        required_weekly_hours=item.required_weekly_hours,
        above_35_hours=item.above_35_hours,
        class_ids=list(item.class_ids),
    )
