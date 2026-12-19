"""Service for per-class authorizations to schedule past preferred_end_date (W10)."""

from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.core.exceptions import AppError
from app.scheduler.infrastructure.models import SchedulerClassDeadlineAuthorization
from app.services.scheduler_state_service import SchedulerStateService, record_scheduler_change

_ENTITY_TYPE = "scheduler_class_deadline_authorization"


async def _require_active_school_year(
    db: AsyncSession, organization_id: int
) -> models.SchedulerSchoolYear:
    year = await SchedulerStateService(db).get_active_school_year(organization_id, for_update=True)
    if year is None:
        raise AppError(
            kind="not_found",
            code="scheduler_state_not_configured",
            detail="O ano letivo ativo não está configurado.",
        )
    return year


async def _list_for_year(
    db: AsyncSession, organization_id: int, school_year_id: int
) -> list[schemas.SchedulerDeadlineAuthorizationRead]:
    rows = (
        await db.execute(
            select(
                SchedulerClassDeadlineAuthorization.id,
                SchedulerClassDeadlineAuthorization.school_year_id,
                SchedulerClassDeadlineAuthorization.class_id,
                models.Class.name.label("class_name"),
                SchedulerClassDeadlineAuthorization.authorized_by_membership_id,
                models.OrganizationMembership.organization_display_name.label("authorized_by_name"),
                SchedulerClassDeadlineAuthorization.authorized_at,
            )
            .join(
                models.Class,
                (
                    models.Class.organization_id
                    == SchedulerClassDeadlineAuthorization.organization_id
                )
                & (models.Class.id == SchedulerClassDeadlineAuthorization.class_id),
            )
            .outerjoin(
                models.OrganizationMembership,
                (
                    models.OrganizationMembership.organization_id
                    == SchedulerClassDeadlineAuthorization.organization_id
                )
                & (
                    models.OrganizationMembership.id
                    == SchedulerClassDeadlineAuthorization.authorized_by_membership_id
                ),
            )
            .where(
                SchedulerClassDeadlineAuthorization.organization_id == organization_id,
                SchedulerClassDeadlineAuthorization.school_year_id == school_year_id,
            )
            .order_by(models.Class.name, SchedulerClassDeadlineAuthorization.class_id)
        )
    ).all()
    return [
        schemas.SchedulerDeadlineAuthorizationRead(
            id=row.id,
            school_year_id=row.school_year_id,
            class_id=row.class_id,
            class_name=row.class_name,
            authorized_by_membership_id=row.authorized_by_membership_id,
            authorized_by_name=row.authorized_by_name,
            authorized_at=row.authorized_at,
        )
        for row in rows
    ]


async def _authorized_class_ids(
    db: AsyncSession, organization_id: int, school_year_id: int
) -> list[int]:
    return sorted(
        (
            await db.scalars(
                select(SchedulerClassDeadlineAuthorization.class_id).where(
                    SchedulerClassDeadlineAuthorization.organization_id == organization_id,
                    SchedulerClassDeadlineAuthorization.school_year_id == school_year_id,
                )
            )
        ).all()
    )


async def list_authorizations(
    db: AsyncSession,
    organization_id: int,
) -> list[schemas.SchedulerDeadlineAuthorizationRead]:
    """Return active-year deadline authorizations enriched with class and actor names."""
    year = await SchedulerStateService(db).get_active_school_year(organization_id)
    if year is None:
        return []
    return await _list_for_year(db, organization_id, year.id)


async def grant_authorizations(
    db: AsyncSession,
    organization_id: int,
    class_ids: list[int],
    *,
    authorized_by_membership_id: int,
) -> list[schemas.SchedulerDeadlineAuthorizationRead]:
    """Idempotently authorize active classes to extend past preferred_end_date."""
    year = await _require_active_school_year(db, organization_id)
    requested_ids = sorted(set(class_ids))
    if not requested_ids:
        return await _list_for_year(db, organization_id, year.id)
    existing_classes = set(
        (
            await db.scalars(
                select(models.Class.id).where(
                    models.Class.organization_id == organization_id,
                    models.Class.id.in_(requested_ids),
                    models.Class.is_archived.is_(False),
                )
            )
        ).all()
    )
    missing = sorted(set(requested_ids) - existing_classes)
    if missing:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail=f"Class(es) {missing} not found in organization {organization_id}.",
        )

    before_ids = await _authorized_class_ids(db, organization_id, year.id)
    stmt = (
        pg_insert(SchedulerClassDeadlineAuthorization)
        .values(
            [
                {
                    "organization_id": organization_id,
                    "school_year_id": year.id,
                    "class_id": class_id,
                    "authorized_by_membership_id": authorized_by_membership_id,
                }
                for class_id in requested_ids
            ]
        )
        .on_conflict_do_nothing(
            index_elements=["organization_id", "school_year_id", "class_id"],
        )
        .returning(SchedulerClassDeadlineAuthorization.class_id)
    )
    inserted_ids = sorted((await db.scalars(stmt)).all())
    await db.flush()

    if inserted_ids:
        after_ids = sorted(set(before_ids) | set(inserted_ids))
        await record_scheduler_change(
            db,
            organization_id,
            entity_type=_ENTITY_TYPE,
            entity_id=inserted_ids[0] if len(inserted_ids) == 1 else None,
            operation=models.SchedulerStateChangeOperation.CREATE,
            before={"class_ids": before_ids},
            after={"class_ids": after_ids},
            changed_by_membership_id=authorized_by_membership_id,
            metadata={"action": "grant", "added_class_ids": inserted_ids},
        )
        await db.flush()

    return await _list_for_year(db, organization_id, year.id)


async def revoke_authorization(
    db: AsyncSession,
    organization_id: int,
    class_id: int,
    *,
    revoked_by_membership_id: int,
) -> None:
    """Revoke one class authorization without touching past/given lessons."""
    year = await _require_active_school_year(db, organization_id)
    before_ids = await _authorized_class_ids(db, organization_id, year.id)
    deleted_id = await db.scalar(
        delete(SchedulerClassDeadlineAuthorization)
        .where(
            SchedulerClassDeadlineAuthorization.organization_id == organization_id,
            SchedulerClassDeadlineAuthorization.school_year_id == year.id,
            SchedulerClassDeadlineAuthorization.class_id == class_id,
        )
        .returning(SchedulerClassDeadlineAuthorization.id)
    )
    if deleted_id is None:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail=f"Deadline authorization for class {class_id} was not found.",
        )

    after_ids = [cid for cid in before_ids if cid != class_id]
    await record_scheduler_change(
        db,
        organization_id,
        entity_type=_ENTITY_TYPE,
        entity_id=class_id,
        operation=models.SchedulerStateChangeOperation.DELETE,
        before={"class_ids": before_ids},
        after={"class_ids": after_ids},
        changed_by_membership_id=revoked_by_membership_id,
        metadata={"action": "revoke", "revoked_class_id": class_id},
    )
    await db.flush()
