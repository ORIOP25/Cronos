"""Availability readers: which timeslots a submitted teacher or class left blank (W05).

A resource that has not submitted its availability is free everywhere, so it never
appears here. A submitted resource is blank on every timeslot without a row, in
every week (a timeslot marked in either alternation week is not blank).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from typing import Literal

from sqlalchemy import Select, and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Availability,
    Class,
    ClassAvailability,
    MembershipLifecycleStatus,
    OrganizationMembership,
    Teacher,
    Timeslot,
)
from app.services import grid_version_service


async def _effective_timeslot_ids(
    db: AsyncSession,
    organization_id: int,
    timeslot_ids: Collection[int] | None,
    *,
    building_id: int | None = None,
) -> list[int]:
    """Explicit ids win; otherwise use the blocks of the visible grid version."""
    if building_id is not None:
        building = await grid_version_service.resolve_grid_building(
            db, organization_id, building_id
        )
        building_id = building.id
    if timeslot_ids is not None:
        return list(timeslot_ids)
    resolved = await grid_version_service.resolve_grid(
        db,
        organization_id,
        await grid_version_service.school_today(db, organization_id),
        building_id=building_id,
    )
    return [slot.id for slot in resolved.blocks]


def _teaching_member_ids(organization_id: int, teacher_ids: Collection[int] | None) -> Select:
    """Teachers whose membership is active and allowed to teach."""
    query = (
        select(Teacher.id)
        .join(
            OrganizationMembership,
            OrganizationMembership.id == Teacher.organization_membership_id,
        )
        .where(
            Teacher.organization_id == organization_id,
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.lifecycle_status == MembershipLifecycleStatus.active,
            OrganizationMembership.can_teach.is_(True),
        )
    )
    if teacher_ids is not None:
        query = query.where(Teacher.id.in_(teacher_ids))
    return query


async def blank_slots_by_resource(
    db: AsyncSession,
    organization_id: int,
    *,
    resource: Literal["teacher", "class"],
    timeslot_ids: Collection[int],
    resource_ids: Collection[int] | None = None,
) -> dict[int, frozenset[int]]:
    """Map each submitted teacher or class to its blank timeslots among ``timeslot_ids``."""
    owner, flag, table, owner_column = (
        (Teacher, Teacher.availability_submitted, Availability, Availability.teacher_id)
        if resource == "teacher"
        else (Class, Class.availability_submitted, ClassAvailability, ClassAvailability.class_id)
    )
    submitted = select(owner.id.label("owner_id")).where(
        owner.organization_id == organization_id, flag.is_(True)
    )
    if resource_ids is not None:
        ids = list(resource_ids)
        if not ids:
            return {}
        submitted = submitted.where(owner.id.in_(ids))
    submitted_rows = submitted.subquery()
    rows = (
        await db.execute(
            select(submitted_rows.c.owner_id, table.timeslot_id).select_from(
                submitted_rows.outerjoin(
                    table,
                    and_(
                        table.organization_id == organization_id,
                        owner_column == submitted_rows.c.owner_id,
                        table.timeslot_id.in_(timeslot_ids),
                    ),
                )
            )
        )
    ).all()
    submitted_ids: set[int] = set()
    marked: dict[int, set[int]] = defaultdict(set)
    for resource_id, timeslot_id in rows:
        submitted_ids.add(resource_id)
        if timeslot_id is not None:
            marked[resource_id].add(timeslot_id)
    all_slots = set(timeslot_ids)
    return {rid: frozenset(all_slots - marked[rid]) for rid in submitted_ids}


class AvailabilityMatrixInspector:
    """Read-only checks over teacher availability. ZERO writes."""

    @classmethod
    async def fully_impossible_teacher_ids(
        cls,
        db: AsyncSession,
        *,
        organization_id: int,
        teacher_ids: Collection[int] | None = None,
        timeslot_ids: Collection[int] | None = None,
        building_id: int | None = None,
    ) -> set[int]:
        """Active teachers that submitted a grid with no mark on any given timeslot."""
        all_slots = set(
            await _effective_timeslot_ids(
                db, organization_id, timeslot_ids, building_id=building_id
            )
        )
        existing = set(
            await db.scalars(
                select(Timeslot.id).where(
                    Timeslot.organization_id == organization_id, Timeslot.id.in_(all_slots)
                )
            )
        )
        if not existing:
            return set()
        teachers = set(await db.scalars(_teaching_member_ids(organization_id, teacher_ids)))
        blank = await blank_slots_by_resource(
            db,
            organization_id,
            resource="teacher",
            timeslot_ids=existing,
            resource_ids=teachers,
        )
        return {teacher_id for teacher_id, slots in blank.items() if slots == existing}
