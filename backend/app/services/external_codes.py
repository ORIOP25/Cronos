"""External codes: the school's own code for a class or a room, unique among live rows."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.core.exceptions import AppError

CODE_ONLY = {"external_code"}


def only_a_code_changes(update_data: dict) -> bool:
    """A code never affects the timetable, so editing only it is not a planning change."""
    return bool(update_data) and update_data.keys() <= CODE_ONLY


async def ensure_code_free(
    db: AsyncSession,
    model: type[models.Class] | type[models.Room],
    organization_id: int,
    code: str | None,
    own_id: int | None = None,
) -> None:
    """Refuse a code that another live class or room of the school already uses."""
    if code is None:
        return
    query = select(model.id).where(
        model.organization_id == organization_id,
        model.external_code == code,
        model.is_archived.is_(False),
    )
    if own_id is not None:
        query = query.where(model.id != own_id)
    if await db.scalar(query.limit(1)) is not None:
        raise AppError(
            kind="conflict",
            code="external_code_in_use",
            detail=f"External code {code} is already used by another {model.__tablename__}.",
            public_context={"resource": model.__tablename__, "external_code": code},
        )
