from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app import models
from app.core.task_keys import resolve_repair_window_days
from app.scheduler.domain.calendar import first_editable_grid_date
from app.scheduler.domain.candidate import DEFAULT_TRAVEL_MINUTES
from app.scheduler.domain.grid_versions import GridVersionRef, select_effective_grid_version
from app.scheduler.domain.priorities import school_priority_weights
from app.scheduler.domain.role_capacity import (
    DEFAULT_ROLE_MARGIN_PERCENT,
    DEFAULT_ROLE_WEEKS_PER_YEAR,
)
from app.scheduler.domain.school_rules import SchoolRule
from app.scheduler.domain.serialization import (
    canonical_json,
    canonical_json_value,
    payload_digest,
)
from app.scheduler.infrastructure.models import SchedulerClassDeadlineAuthorization
from app.scheduler.infrastructure.rule_translation import load_school_rules
from app.services import grid_version_service
from app.services.student_group_policy import group_input


def _own_module_values(row) -> dict[str, int]:
    """The teacher, hours and order a class gave a module. Empty values stay out of the digest."""
    own = {
        "teacher_id": row.teacher_id,
        "required_minutes": row.required_minutes,
        "order": row.order,
    }
    return {name: value for name, value in own.items() if value is not None}


def _own_block_values(row) -> dict[str, int | bool]:
    """The block rules of a subject; unset ones stay out of the digest (F4-I06)."""
    own = {
        name: getattr(row, name)
        for name in (
            "block_min",
            "block_max",
            "block_day_max",
            "block_single_shift",
            "is_concentrated",
        )
    }
    return {name: value for name, value in own.items() if value not in (None, False)}


class SchedulerFingerprintError(RuntimeError):
    pass


def _constraint_payload(row) -> dict:
    values = {
        "class_id": row.class_id,
        "subject_id": row.subject_id,
        "teacher_id": row.teacher_id,
        "room_id": row.room_id,
        "timeslot_id": row.timeslot_id,
        "date": row.constraint_date,
        "day_of_week": row.day_of_week,
    }
    return {key: value for key, value in values.items() if value is not None}


def _rule_input(rule: SchoolRule) -> dict:
    """What a school rule asks for; not who wrote it or when."""
    return {
        "kind": rule.kind,
        "strength": rule.strength,
        "starts_on": rule.starts_on,
        "ends_on": rule.ends_on,
        "weekdays": sorted(rule.weekdays),
        "dates": sorted(rule.dates),
        "repeat_weeks": rule.repeat_weeks,
        "repeat_anchor": rule.repeat_anchor,
        "start_time": rule.start_time,
        "end_time": rule.end_time,
        "params": dict(rule.params),
        "targets": sorted((row.kind, row.id, row.role) for row in rule.targets),
    }


def _teacher_snapshot(row) -> dict:
    """Serialize one eligible teacher, adding the presence rule only when it differs.

    The default rule (lunch required, no minimum) keeps the legacy ``{"id": ...}``
    shape, so a schedule input without presence rules has the same digest as before.
    """
    entry: dict = {"id": row.id}
    if not row.lunch_required or row.minimum_presence_hours is not None:
        entry.update(
            {
                "lunch_required": row.lunch_required,
                "minimum_presence_hours": row.minimum_presence_hours,
                "maximum_presence_gap_hours": row.maximum_presence_gap_hours,
            }
        )
    return entry


def _class_snapshot(row, *, include_building_id: bool = False) -> dict:
    """Serialize one class, adding its home room only when it has one.

    Automática keeps the legacy shape, so a school without home rooms keeps its digest.
    The building enters only for a multi-building school, keeping single-building digests.
    """
    entry: dict = {
        "id": row.id,
        "size": row.size,
        "grade_level": row.grade_level,
        "start_year": row.start_year,
        "end_year": row.end_year,
        "course_id": row.course_id,
    }
    if include_building_id:
        entry["building_id"] = row.building_id
    if row.home_room_id is not None:
        entry["home_room_id"] = row.home_room_id
    return entry


@dataclass(frozen=True)
class SchedulerFingerprint:
    value: str
    snapshot: dict


@dataclass(frozen=True)
class RepairPolicySnapshot:
    value: str
    snapshot: dict
    editable_start_date: date


class SchedulerFingerprintService:
    def __init__(self, db: AsyncSession):
        self._db = db

    async def repair_policy_snapshot(
        self,
        organization_id: int,
        school_year_id: int,
        *,
        now: datetime | None = None,
    ) -> RepairPolicySnapshot:
        school_year = await self._db.scalar(
            select(models.SchedulerSchoolYear).where(
                models.SchedulerSchoolYear.id == school_year_id,
                models.SchedulerSchoolYear.organization_id == organization_id,
            )
        )
        settings = await self._db.scalar(
            select(models.OrganizationSettings).where(
                models.OrganizationSettings.organization_id == organization_id
            )
        )
        if school_year is None:
            raise SchedulerFingerprintError("Scheduler school year was not found.")
        if settings is None:
            raise SchedulerFingerprintError("Organization scheduler settings were not found.")

        instant = now or datetime.now(UTC)
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise SchedulerFingerprintError("Repair policy snapshot time must be timezone-aware.")
        try:
            school_timezone = ZoneInfo(school_year.timezone)
        except ZoneInfoNotFoundError as exc:
            raise SchedulerFingerprintError(
                f"Unknown school timezone: {school_year.timezone}"
            ) from exc

        if (
            settings.repair_stability_window_days is not None
            and settings.repair_stability_window_days < 0
        ):
            raise SchedulerFingerprintError("Repair stability window cannot be negative.")
        stability_window_days = resolve_repair_window_days(settings)
        school_today = instant.astimezone(school_timezone).date()
        resolved_grid = await grid_version_service.resolve_grid(
            self._db, organization_id, school_today
        )
        grid_days = sorted({block.day_of_week for block in resolved_grid.blocks})
        editable_start_date = first_editable_grid_date(
            school_today,
            school_year.start_date,
            set(grid_days),
            stability_window_days,
        )
        snapshot = canonical_json_value(
            {
                "repair_stability_window_days": stability_window_days,
                "school_timezone": school_year.timezone,
                "school_today": school_today,
                "grid_days": grid_days,
                "editable_start_date": editable_start_date,
            }
        )
        return RepairPolicySnapshot(
            value=payload_digest(snapshot),
            snapshot=snapshot,
            editable_start_date=editable_start_date,
        )

    async def generation_input_fingerprint(
        self,
        organization_id: int,
        school_year_id: int,
        strategy: models.ScheduleGenerationStrategy,
        grid_version_id: int | None = None,
    ) -> SchedulerFingerprint:
        snapshot = await self.generation_input_snapshot(
            organization_id,
            school_year_id,
            strategy,
            grid_version_id=grid_version_id,
        )
        return SchedulerFingerprint(value=payload_digest(snapshot), snapshot=snapshot)

    async def _class_hour_inputs(
        self, organization_id: int, grid_settings: models.OrganizationGridSettings | None
    ) -> dict:
        """Only what is set, so a school without limits keeps its fingerprint."""
        inputs: dict = {}
        if grid_settings is not None:
            limits = {
                name: value
                for name in ("class_max_day_minutes", "class_max_week_minutes")
                if (value := getattr(grid_settings, name)) is not None
            }
            if limits:
                inputs["class_hour_limits"] = limits
            if grid_settings.short_day_enabled:
                inputs["short_day"] = {
                    name: getattr(grid_settings, name)
                    for name in (
                        "short_day_single_minutes",
                        "short_day_each_minutes",
                        "short_day_with_group_minutes",
                    )
                }
        turn = models.BuildingLunchTurn
        turns = (
            await self._db.execute(
                select(turn.building_id, turn.start_time, turn.end_time)
                .where(turn.organization_id == organization_id)
                .order_by(turn.building_id, turn.start_time)
            )
        ).all()
        if turns:
            inputs["lunch_turns"] = [list(row) for row in turns]
        return inputs

    async def _student_group_inputs(self, organization_id: int) -> dict:
        """No key without groups, so a school without them keeps its fingerprint."""
        groups = (
            await self._db.scalars(
                select(models.StudentGroup)
                .options(selectinload(models.StudentGroup.classes))
                .where(models.StudentGroup.organization_id == organization_id)
                .order_by(models.StudentGroup.id)
                .execution_options(populate_existing=True)
            )
        ).all()
        return {"student_groups": [group_input(group) for group in groups]} if groups else {}

    async def generation_input_snapshot(
        self,
        organization_id: int,
        school_year_id: int,
        strategy: models.ScheduleGenerationStrategy,
        grid_version_id: int | None = None,
    ) -> dict:
        school_year = await self._db.scalar(
            select(models.SchedulerSchoolYear).where(
                models.SchedulerSchoolYear.id == school_year_id,
                models.SchedulerSchoolYear.organization_id == organization_id,
            )
        )
        state = await self._db.scalar(
            select(models.SchedulerSchoolYearState).where(
                models.SchedulerSchoolYearState.school_year_id == school_year_id,
                models.SchedulerSchoolYearState.organization_id == organization_id,
            )
        )
        if school_year is None or state is None:
            raise SchedulerFingerprintError("Scheduler school-year state was not found.")

        class_rows = (
            await self._db.execute(
                select(
                    models.Class.id,
                    models.Class.size,
                    models.Class.grade_level,
                    models.Class.start_year,
                    models.Class.end_year,
                    models.Class.course_id,
                    models.Class.home_room_id,
                    models.Class.building_id,
                ).where(
                    models.Class.organization_id == organization_id,
                    models.Class.is_archived.is_(False),
                )
            )
        ).all()
        class_ids = {row.id for row in class_rows}
        building_rows = (
            await self._db.scalars(
                select(models.SchoolBuilding)
                .where(models.SchoolBuilding.organization_id == organization_id)
                .order_by(models.SchoolBuilding.id)
            )
        ).all()
        multi_building = len(building_rows) > 1
        building_day_rows = (
            await self._db.scalars(
                select(models.ClassBuildingDay)
                .where(models.ClassBuildingDay.organization_id == organization_id)
                .order_by(
                    models.ClassBuildingDay.class_id,
                    models.ClassBuildingDay.weekday,
                    models.ClassBuildingDay.building_id,
                    models.ClassBuildingDay.valid_from.nullsfirst(),
                    models.ClassBuildingDay.id,
                )
            )
        ).all()

        assignment_rows = (
            (
                await self._db.execute(
                    select(
                        models.ClassSubjectLink.id,
                        models.ClassSubjectLink.class_id,
                        models.ClassSubjectLink.subject_id,
                        models.ClassSubjectLink.grade_level,
                        models.ClassSubjectLink.teacher_id,
                    ).where(
                        models.ClassSubjectLink.organization_id == organization_id,
                        models.ClassSubjectLink.class_id.in_(class_ids),
                    )
                )
            ).all()
            if class_ids
            else []
        )
        link_ids = {row.id for row in assignment_rows}
        selection_rows = (
            (
                await self._db.execute(
                    select(
                        models.ClassSubjectLink.class_id,
                        models.ClassSubjectLink.subject_id,
                        models.ClassSubjectLink.grade_level,
                        models.class_subject_module.c.module_id,
                        models.class_subject_module.c.teacher_id,
                        models.class_subject_module.c.required_minutes,
                        models.class_subject_module.c.order,
                    )
                    .select_from(models.class_subject_module)
                    .join(
                        models.ClassSubjectLink,
                        and_(
                            models.ClassSubjectLink.organization_id
                            == models.class_subject_module.c.organization_id,
                            models.ClassSubjectLink.id
                            == models.class_subject_module.c.class_subject_link_id,
                        ),
                    )
                    .where(
                        models.class_subject_module.c.organization_id == organization_id,
                        models.class_subject_module.c.class_subject_link_id.in_(link_ids),
                    )
                )
            ).all()
            if link_ids
            else []
        )
        subject_ids = {row.subject_id for row in assignment_rows}
        teacher_ids = {row.teacher_id for row in assignment_rows if row.teacher_id is not None}
        teacher_ids |= {row.teacher_id for row in selection_rows if row.teacher_id is not None}
        teacher_rows = (
            (
                await self._db.execute(
                    select(
                        models.Teacher.id,
                        models.Teacher.lunch_required,
                        models.Teacher.minimum_presence_hours,
                        models.Teacher.maximum_presence_gap_hours,
                    )
                    .join(
                        models.OrganizationMembership,
                        models.OrganizationMembership.id
                        == models.Teacher.organization_membership_id,
                    )
                    .where(
                        models.Teacher.organization_id == organization_id,
                        models.OrganizationMembership.organization_id == organization_id,
                        models.OrganizationMembership.lifecycle_status
                        == models.MembershipLifecycleStatus.active,
                        models.OrganizationMembership.can_teach.is_(True),
                        models.Teacher.id.in_(teacher_ids),
                    )
                )
            ).all()
            if teacher_ids
            else []
        )
        eligible_teacher_ids = {row.id for row in teacher_rows}
        qualification_rows = (
            (
                await self._db.execute(
                    select(
                        models.teacher_subject_link.c.teacher_id,
                        models.teacher_subject_link.c.subject_id,
                    ).where(
                        models.teacher_subject_link.c.organization_id == organization_id,
                        models.teacher_subject_link.c.teacher_id.in_(eligible_teacher_ids),
                        models.teacher_subject_link.c.subject_id.in_(subject_ids),
                    )
                )
            ).all()
            if eligible_teacher_ids and subject_ids
            else []
        )

        subject_rows = (
            (
                await self._db.execute(
                    select(
                        models.Subject.id,
                        models.Subject.room_type_id,
                        models.Subject.block_min,
                        models.Subject.block_max,
                        models.Subject.block_day_max,
                        models.Subject.block_single_shift,
                        models.Subject.is_concentrated,
                        models.Subject.requires_computers,
                        models.Subject.is_technological,
                    ).where(
                        models.Subject.organization_id == organization_id,
                        models.Subject.is_archived.is_(False),
                        models.Subject.id.in_(subject_ids),
                    )
                )
            ).all()
            if subject_ids
            else []
        )
        module_rows = (
            (
                await self._db.execute(
                    select(
                        models.Module.id,
                        models.Module.subject_id,
                        models.Module.required_minutes,
                        models.Module.order,
                    ).where(
                        models.Module.organization_id == organization_id,
                        models.Module.subject_id.in_(subject_ids),
                    )
                )
            ).all()
            if subject_ids
            else []
        )
        module_ids = {row.id for row in module_rows}
        progress_rows = (
            (
                await self._db.execute(
                    select(
                        models.ProgressLedgerEntry.class_id,
                        models.ProgressLedgerEntry.module_id,
                        func.sum(models.ProgressLedgerEntry.completed_minutes_delta).label(
                            "completed_minutes"
                        ),
                    )
                    .where(
                        models.ProgressLedgerEntry.organization_id == organization_id,
                        models.ProgressLedgerEntry.class_id.in_(class_ids),
                        models.ProgressLedgerEntry.module_id.in_(module_ids),
                    )
                    .group_by(
                        models.ProgressLedgerEntry.class_id,
                        models.ProgressLedgerEntry.module_id,
                    )
                )
            ).all()
            if class_ids and module_ids
            else []
        )
        joint_group_rows = (
            await self._db.execute(
                select(
                    models.JointLessonGroup.id,
                    models.JointLessonGroup.subject_id,
                )
                .where(models.JointLessonGroup.organization_id == organization_id)
                .order_by(models.JointLessonGroup.id)
            )
        ).all()
        joint_lesson_groups: list[dict] = []
        if joint_group_rows:
            group_ids = [row.id for row in joint_group_rows]
            joint_class_rows = (
                await self._db.execute(
                    select(
                        models.joint_lesson_group_member.c.group_id,
                        models.ClassSubjectLink.class_id,
                    )
                    .join(
                        models.ClassSubjectLink,
                        models.ClassSubjectLink.id
                        == models.joint_lesson_group_member.c.class_subject_link_id,
                    )
                    .where(
                        models.joint_lesson_group_member.c.organization_id == organization_id,
                        models.joint_lesson_group_member.c.group_id.in_(group_ids),
                    )
                    .order_by(
                        models.joint_lesson_group_member.c.group_id,
                        models.ClassSubjectLink.class_id,
                    )
                )
            ).all()
            joint_module_rows = (
                await self._db.execute(
                    select(
                        models.joint_lesson_group_module.c.group_id,
                        models.joint_lesson_group_module.c.module_id,
                    )
                    .where(
                        models.joint_lesson_group_module.c.organization_id == organization_id,
                        models.joint_lesson_group_module.c.group_id.in_(group_ids),
                    )
                    .order_by(
                        models.joint_lesson_group_module.c.group_id,
                        models.joint_lesson_group_module.c.module_id,
                    )
                )
            ).all()
            classes_by_group: dict[int, list[int]] = {}
            for group_id, class_id in joint_class_rows:
                classes_by_group.setdefault(group_id, []).append(class_id)
            modules_by_group: dict[int, list[int]] = {}
            for group_id, module_id in joint_module_rows:
                modules_by_group.setdefault(group_id, []).append(module_id)
            joint_lesson_groups = [
                {
                    "subject_id": row.subject_id,
                    "class_ids": classes_by_group.get(row.id, []),
                    "module_ids": modules_by_group.get(row.id, []),
                }
                for row in joint_group_rows
            ]

        versions = list(
            (
                await self._db.scalars(
                    select(models.GridVersion)
                    .where(models.GridVersion.organization_id == organization_id)
                    .order_by(models.GridVersion.effective_date, models.GridVersion.id)
                )
            ).all()
        )
        included = [
            version
            for version in versions
            if version.state == models.GridVersionState.ACTIVE
            or (grid_version_id is not None and version.id == grid_version_id)
        ]
        if grid_version_id is not None and all(
            version.id != grid_version_id for version in included
        ):
            raise SchedulerFingerprintError("Grid version was not found.")
        included.sort(key=lambda version: (version.effective_date, version.id))
        today = await grid_version_service.school_today(self._db, organization_id)
        blocks_by_version = {
            version.id: await grid_version_service.get_version_blocks(
                self._db, organization_id, version.id
            )
            for version in included
        }
        versions_by_building: dict[int, list[models.GridVersion]] = {}
        for version in included:
            versions_by_building.setdefault(version.building_id, []).append(version)
        grid_rows: list[dict] = []
        for building_id in sorted(versions_by_building):
            building_versions = sorted(
                versions_by_building[building_id],
                key=lambda version: (version.effective_date, version.id),
            )
            for index, version in enumerate(building_versions):
                next_effective = (
                    building_versions[index + 1].effective_date
                    if index + 1 < len(building_versions)
                    else None
                )
                valid_to = (
                    (next_effective - timedelta(days=1)).isoformat()
                    if next_effective is not None
                    else None
                )
                for block in blocks_by_version[version.id]:
                    grid_rows.append(
                        {
                            "id": block.id,
                            "day_of_week": block.day_of_week,
                            "start_time": block.start_time,
                            "end_time": block.end_time,
                            "grid_version_id": version.id,
                            "valid_from": version.effective_date.isoformat(),
                            "valid_to": valid_to,
                        }
                    )
        first_building = (
            min(building_rows, key=lambda building: (building.sort_order, building.id))
            if building_rows
            else None
        )
        first_building_versions = (
            [
                version
                for version in versions
                if version.building_id == first_building.id
                and version.state == models.GridVersionState.ACTIVE
            ]
            if first_building is not None
            else []
        )
        first_references = [
            GridVersionRef(
                id=version.id,
                effective_date=version.effective_date,
                state=version.state.value,
            )
            for version in first_building_versions
        ]
        selected_first_id = (
            select_effective_grid_version(first_references, today) if first_references else None
        )
        first_building_blocks = (
            blocks_by_version.get(selected_first_id, ()) if selected_first_id is not None else ()
        )
        if grid_version_id is None and not first_building_blocks:
            legacy_blocks = (
                await self._db.scalars(
                    select(models.Timeslot)
                    .where(
                        models.Timeslot.organization_id == organization_id,
                        models.Timeslot.grid_version_id.is_(None),
                    )
                    .order_by(models.Timeslot.day_of_week, models.Timeslot.start_time)
                )
            ).all()
            grid_rows.extend(
                {
                    "id": block.id,
                    "day_of_week": block.day_of_week,
                    "start_time": block.start_time,
                    "end_time": block.end_time,
                    "grid_version_id": None,
                    "valid_from": None,
                    "valid_to": None,
                }
                for block in legacy_blocks
            )
        if grid_version_id is not None:
            grid_version = next(version for version in included if version.id == grid_version_id)
        else:
            grid_version = await grid_version_service.resolve_grid_version(
                self._db, organization_id, today
            )
        availability_rows = (
            (
                await self._db.execute(
                    select(
                        models.Availability.teacher_id,
                        models.Availability.timeslot_id,
                        models.Availability.score,
                        models.Availability.week,
                    ).where(
                        models.Availability.organization_id == organization_id,
                        models.Availability.teacher_id.in_(eligible_teacher_ids),
                    )
                )
            ).all()
            if eligible_teacher_ids
            else []
        )
        teacher_mark_rows = (
            (
                await self._db.execute(
                    select(
                        models.Teacher.id,
                        models.Teacher.availability_submitted,
                        models.Teacher.availability_alternation_start,
                    ).where(
                        models.Teacher.organization_id == organization_id,
                        models.Teacher.id.in_(eligible_teacher_ids),
                    )
                )
            ).all()
            if eligible_teacher_ids
            else []
        )
        teacher_lunch_rows = (
            (
                await self._db.execute(
                    select(
                        models.TeacherLunchPreference.teacher_id,
                        models.TeacherLunchPreference.weekday,
                        models.TeacherLunchPreference.week,
                        models.TeacherLunchPreference.start_time,
                    ).where(
                        models.TeacherLunchPreference.organization_id == organization_id,
                        models.TeacherLunchPreference.teacher_id.in_(eligible_teacher_ids),
                    )
                )
            ).all()
            if eligible_teacher_ids
            else []
        )
        submitted_class_ids = (
            (
                await self._db.scalars(
                    select(models.Class.id).where(
                        models.Class.organization_id == organization_id,
                        models.Class.id.in_(class_ids),
                        models.Class.availability_submitted.is_(True),
                    )
                )
            ).all()
            if class_ids
            else []
        )
        class_availability_rows = (
            (
                await self._db.execute(
                    select(
                        models.ClassAvailability.class_id,
                        models.ClassAvailability.timeslot_id,
                        models.ClassAvailability.score,
                    ).where(
                        models.ClassAvailability.organization_id == organization_id,
                        models.ClassAvailability.class_id.in_(class_ids),
                    )
                )
            ).all()
            if class_ids
            else []
        )
        room_rows = (
            await self._db.execute(
                select(
                    models.Room.id,
                    models.Room.capacity,
                    models.Room.room_type_id,
                    models.Room.building_id,
                    models.Room.computers,
                ).where(
                    models.Room.organization_id == organization_id,
                    models.Room.is_archived.is_(False),
                )
            )
        ).all()
        room_course_rows = (
            await self._db.execute(
                select(models.RoomCourse.room_id, models.RoomCourse.course_id)
                .where(models.RoomCourse.organization_id == organization_id)
                .order_by(models.RoomCourse.room_id, models.RoomCourse.course_id)
            )
        ).all()
        event_rows = (
            await self._db.execute(
                select(
                    models.SchoolCalendarEvent.id,
                    models.SchoolCalendarEvent.start_date,
                    models.SchoolCalendarEvent.end_date,
                    models.SchoolCalendarEvent.event_type,
                    models.SchoolCalendarEvent.source,
                    models.SchoolCalendarEvent.school_year_start_year,
                ).where(
                    models.SchoolCalendarEvent.organization_id == organization_id,
                    models.SchoolCalendarEvent.end_date >= school_year.start_date,
                    models.SchoolCalendarEvent.start_date <= school_year.hard_end_date,
                    models.SchoolCalendarEvent.applies_to_school_year(school_year.start_date.year),
                )
            )
        ).all()
        event_class_rows = []
        if event_rows:
            event_class_rows = (
                await self._db.execute(
                    select(
                        models.SchoolCalendarEventClass.calendar_event_id,
                        models.SchoolCalendarEventClass.class_id,
                    )
                    .where(
                        models.SchoolCalendarEventClass.organization_id == organization_id,
                        models.SchoolCalendarEventClass.calendar_event_id.in_(
                            [row.id for row in event_rows]
                        ),
                    )
                    .order_by(
                        models.SchoolCalendarEventClass.calendar_event_id,
                        models.SchoolCalendarEventClass.class_id,
                    )
                )
            ).all()
        class_ids_by_event: dict[int, list[int]] = {}
        for link in event_class_rows:
            class_ids_by_event.setdefault(link.calendar_event_id, []).append(link.class_id)
        constraint_rows = (
            await self._db.execute(
                select(
                    models.Constraint.id,
                    models.Constraint.rule_type,
                    models.Constraint.class_id,
                    models.Constraint.subject_id,
                    models.Constraint.teacher_id,
                    models.Constraint.room_id,
                    models.Constraint.timeslot_id,
                    models.Constraint.constraint_date,
                    models.Constraint.day_of_week,
                ).where(models.Constraint.organization_id == organization_id)
            )
        ).all()
        grid_settings = await self._db.scalar(
            select(models.OrganizationGridSettings).where(
                models.OrganizationGridSettings.organization_id == organization_id
            )
        )
        priority_levels = await self._db.scalar(
            select(models.OrganizationSettings.schedule_priorities).where(
                models.OrganizationSettings.organization_id == organization_id
            )
        )
        authorized_class_ids = (
            await self._db.scalars(
                select(SchedulerClassDeadlineAuthorization.class_id).where(
                    SchedulerClassDeadlineAuthorization.organization_id == organization_id,
                    SchedulerClassDeadlineAuthorization.school_year_id == school_year_id,
                )
            )
        ).all()
        role_rows = (
            await self._db.execute(
                select(
                    models.TeacherRole.id,
                    models.TeacherRole.teacher_id,
                    models.TeacherRole.role_type_id,
                    models.TeacherRole.annual_minutes,
                    models.TeacherRole.protected,
                )
                .where(models.TeacherRole.organization_id == organization_id)
                .order_by(models.TeacherRole.id)
            )
        ).all()
        role_slot_rows = (
            (
                await self._db.execute(
                    select(
                        models.TeacherRole.teacher_id,
                        models.TeacherRoleSlot.timeslot_id,
                        models.TeacherRoleSlot.week,
                    )
                    .join(
                        models.TeacherRole,
                        and_(
                            models.TeacherRole.organization_id == organization_id,
                            models.TeacherRole.id == models.TeacherRoleSlot.teacher_role_id,
                        ),
                    )
                    .where(
                        models.TeacherRoleSlot.organization_id == organization_id,
                        models.TeacherRole.protected.is_(True),
                    )
                    .order_by(
                        models.TeacherRole.teacher_id,
                        models.TeacherRoleSlot.timeslot_id,
                        models.TeacherRoleSlot.week,
                    )
                )
            ).all()
            if role_rows
            else []
        )
        meeting_rows = (
            await self._db.execute(
                select(
                    models.SchoolMeeting.id,
                    models.SchoolMeeting.date,
                    models.SchoolMeeting.start_time,
                    models.SchoolMeeting.end_time,
                    models.SchoolMeeting.role_type_id,
                    models.SchoolMeeting.participant_mode,
                )
                .where(models.SchoolMeeting.organization_id == organization_id)
                .order_by(
                    models.SchoolMeeting.date,
                    models.SchoolMeeting.start_time,
                    models.SchoolMeeting.end_time,
                    models.SchoolMeeting.id,
                )
            )
        ).all()
        meeting_teacher_rows = (
            (
                await self._db.execute(
                    select(
                        models.SchoolMeetingTeacher.meeting_id,
                        models.SchoolMeetingTeacher.teacher_id,
                    )
                    .where(
                        models.SchoolMeetingTeacher.organization_id == organization_id,
                        models.SchoolMeetingTeacher.meeting_id.in_(
                            [row.id for row in meeting_rows]
                        ),
                    )
                    .order_by(
                        models.SchoolMeetingTeacher.meeting_id,
                        models.SchoolMeetingTeacher.teacher_id,
                    )
                )
            ).all()
            if meeting_rows
            else []
        )
        teachers_by_meeting: dict[int, list[int]] = {}
        for meeting_id, teacher_id in meeting_teacher_rows:
            teachers_by_meeting.setdefault(meeting_id, []).append(teacher_id)
        role_weeks_per_year = (
            DEFAULT_ROLE_WEEKS_PER_YEAR
            if grid_settings is None
            else grid_settings.role_weeks_per_year
        )
        role_margin_percent = (
            DEFAULT_ROLE_MARGIN_PERCENT
            if grid_settings is None
            else grid_settings.role_margin_percent
        )

        school_rules = await load_school_rules(self._db, organization_id)
        technological_room_rule = any(
            rule.params.get("technological_only") for rule in school_rules
        )
        snapshot = {
            "organization_id": organization_id,
            "school_year_id": school_year_id,
            "strategy": strategy,
            "schedule_priorities": school_priority_weights(priority_levels).to_dict(),
            "quality_policy_version": "baseline-v1",
            "timezone": school_year.timezone,
            "start_date": school_year.start_date,
            "preferred_end_date": school_year.preferred_end_date,
            "hard_end_date": school_year.hard_end_date,
            "deadline_authorized_class_ids": sorted(authorized_class_ids),
            "scheduler_state_version": state.scheduler_state_version,
            "approved_scheduler_state_version": state.approved_scheduler_state_version,
            "timetable_grid": [dict(row) for row in sorted(grid_rows, key=lambda row: row["id"])],
            "grid_versions": [
                {
                    "id": version.id,
                    "building_id": version.building_id,
                    "effective_date": version.effective_date,
                    "state": version.state.value,
                }
                for version in included
            ],
            "grid_version": None
            if grid_version is None
            else {
                "id": grid_version.id,
                "building_id": grid_version.building_id,
                "effective_date": grid_version.effective_date,
                "state": grid_version.state.value,
            },
            "buildings": [
                {
                    "id": building.id,
                    "code": building.code,
                    "has_own_grid": building.has_own_grid,
                    "sort_order": building.sort_order,
                }
                for building in building_rows
            ],
            "class_building_days": [
                {
                    "class_id": row.class_id,
                    "weekday": row.weekday,
                    "building_id": row.building_id,
                    "valid_from": row.valid_from,
                    "valid_until": row.valid_until,
                }
                for row in building_day_rows
            ],
            "travel_minutes": DEFAULT_TRAVEL_MINUTES
            if grid_settings is None
            else grid_settings.travel_minutes,
            "calendar_events": [
                {
                    "start_date": row.start_date,
                    "end_date": row.end_date,
                    "event_type": row.event_type,
                    "source": row.source,
                    "school_year_start_year": row.school_year_start_year,
                    "class_ids": class_ids_by_event.get(row.id, []),
                }
                for row in sorted(
                    event_rows,
                    key=lambda row: (
                        row.start_date,
                        row.end_date,
                        row.event_type.value,
                        row.source.value,
                        tuple(class_ids_by_event.get(row.id, [])),
                    ),
                )
            ],
            "constraints": [
                {
                    "rule_type": row.rule_type,
                    "rule_payload": _constraint_payload(row),
                }
                for row in sorted(
                    constraint_rows,
                    key=lambda row: (
                        row.rule_type.value,
                        canonical_json(_constraint_payload(row)),
                    ),
                )
            ],
            "lunch_rules": None
            if grid_settings is None
            else {
                "window_start": grid_settings.lunch_window_start,
                "window_end": grid_settings.lunch_window_end,
                "minimum_minutes": grid_settings.lunch_min_duration_minutes,
            },
            "classes": [
                _class_snapshot(row, include_building_id=multi_building)
                for row in sorted(class_rows, key=lambda row: row.id)
            ],
            "subjects": [
                {
                    "id": row.id,
                    "room_type_id": row.room_type_id,
                    **_own_block_values(row),
                    **({"requires_computers": True} if row.requires_computers else {}),
                    **(
                        {"is_technological": True}
                        if technological_room_rule and row.is_technological
                        else {}
                    ),
                }
                for row in sorted(subject_rows, key=lambda row: row.id)
            ],
            "teachers": [
                _teacher_snapshot(row) for row in sorted(teacher_rows, key=lambda row: row.id)
            ],
            "teacher_subject_eligibility": [
                {
                    "teacher_id": row.teacher_id,
                    "subject_id": row.subject_id,
                }
                for row in sorted(
                    qualification_rows,
                    key=lambda row: (row.teacher_id, row.subject_id),
                )
            ],
            "class_subject_requirements": [
                {
                    "class_id": row.class_id,
                    "subject_id": row.subject_id,
                    "grade_level": row.grade_level,
                    "teacher_id": row.teacher_id,
                }
                for row in sorted(
                    assignment_rows,
                    key=lambda row: (
                        row.class_id,
                        row.subject_id,
                        row.grade_level,
                        -1 if row.teacher_id is None else row.teacher_id,
                    ),
                )
            ],
            "class_subject_modules": [
                {
                    "class_id": row.class_id,
                    "subject_id": row.subject_id,
                    "grade_level": row.grade_level,
                    "module_id": row.module_id,
                    **_own_module_values(row),
                }
                for row in sorted(
                    selection_rows,
                    key=lambda row: (
                        row.class_id,
                        row.subject_id,
                        row.grade_level,
                        row.module_id,
                    ),
                )
            ],
            "teacher_availability": [
                {
                    "teacher_id": row.teacher_id,
                    "timeslot_id": row.timeslot_id,
                    "score": row.score,
                    "week": row.week,
                }
                for row in sorted(
                    availability_rows,
                    key=lambda row: (row.teacher_id, row.timeslot_id, row.week),
                )
            ],
            "teacher_availability_marks": [
                {
                    "teacher_id": row.id,
                    "submitted": row.availability_submitted,
                    "alternation_start": row.availability_alternation_start,
                }
                for row in sorted(teacher_mark_rows, key=lambda row: row.id)
            ],
            "teacher_lunch_preferences": [
                {
                    "teacher_id": row.teacher_id,
                    "weekday": row.weekday,
                    "week": row.week,
                    "start_time": row.start_time,
                }
                for row in sorted(
                    teacher_lunch_rows,
                    key=lambda row: (row.teacher_id, row.weekday, row.week),
                )
            ],
            "class_availability_submitted": sorted(submitted_class_ids),
            "class_availability": [
                {
                    "class_id": row.class_id,
                    "timeslot_id": row.timeslot_id,
                    "score": row.score,
                }
                for row in sorted(
                    class_availability_rows,
                    key=lambda row: (row.class_id, row.timeslot_id),
                )
            ],
            "rooms": [
                {
                    "id": row.id,
                    "capacity": row.capacity,
                    "room_type_id": row.room_type_id,
                    **({"building_id": row.building_id} if multi_building else {}),
                    **({"computers": row.computers} if row.computers else {}),
                }
                for row in sorted(room_rows, key=lambda row: row.id)
            ],
            "module_accounting": [
                {
                    "id": row.id,
                    "subject_id": row.subject_id,
                    "required_minutes": row.required_minutes,
                    "sequence": row.order,
                }
                for row in sorted(module_rows, key=lambda row: row.id)
            ],
            "class_progress": [
                {
                    "class_id": row.class_id,
                    "module_id": row.module_id,
                    "completed_minutes": row.completed_minutes,
                }
                for row in sorted(
                    progress_rows,
                    key=lambda row: (row.class_id, row.module_id),
                )
            ],
        }

        if room_course_rows:
            snapshot["room_courses"] = [
                {"room_id": row.room_id, "course_id": row.course_id} for row in room_course_rows
            ]
        if joint_lesson_groups:
            snapshot["joint_lesson_groups"] = joint_lesson_groups
        if role_rows:
            snapshot["role_weeks_per_year"] = role_weeks_per_year
            snapshot["role_margin_percent"] = role_margin_percent
            snapshot["teacher_roles"] = [
                {
                    "teacher_id": row.teacher_id,
                    "role_type_id": row.role_type_id,
                    "annual_minutes": row.annual_minutes,
                    "protected": row.protected,
                }
                for row in role_rows
            ]
            snapshot["teacher_role_slots"] = [
                {
                    "teacher_id": row[0],
                    "timeslot_id": row[1],
                    "week": row[2],
                }
                for row in role_slot_rows
            ]
        else:
            if role_weeks_per_year != DEFAULT_ROLE_WEEKS_PER_YEAR:
                snapshot["role_weeks_per_year"] = role_weeks_per_year
            if role_margin_percent != DEFAULT_ROLE_MARGIN_PERCENT:
                snapshot["role_margin_percent"] = role_margin_percent
        if meeting_rows:
            snapshot["school_meetings"] = sorted(
                (
                    {
                        "date": row.date,
                        "start_time": row.start_time,
                        "end_time": row.end_time,
                        "role_type_id": row.role_type_id,
                        "participant_mode": row.participant_mode,
                        "teacher_ids": teachers_by_meeting.get(row.id, []),
                    }
                    for row in meeting_rows
                ),
                key=lambda row: (
                    row["date"],
                    row["start_time"],
                    row["end_time"],
                    row["role_type_id"] or 0,
                    row["participant_mode"],
                    tuple(row["teacher_ids"]),
                ),
            )

        if school_rules:
            snapshot["school_rules"] = sorted(
                (_rule_input(rule) for rule in school_rules), key=repr
            )
        snapshot.update(await self._class_hour_inputs(organization_id, grid_settings))
        snapshot.update(await self._student_group_inputs(organization_id))

        return canonical_json_value(snapshot)
