from fastapi import APIRouter

from app import schemas
from app.api import deps
from app.core.exceptions import AppError
from app.scheduler.infrastructure.snapshot import SnapshotConfigurationError
from app.services import progression_service

router = APIRouter()


@router.get("", response_model=schemas.ProgressionRead)
async def get_progression(
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.ProgressionRead:
    """Return the active-year progression risk per class, subject, module and teacher."""
    try:
        return await progression_service.get_progression(db, current_user.organization_id)
    except SnapshotConfigurationError as exc:
        raise AppError(
            kind="validation",
            code=exc.code,
            detail=str(exc),
            public_context=exc.public_context or None,
        ) from exc
