from fastapi import APIRouter

from app import schemas
from app.api import deps
from app.services import progression_service

router = APIRouter()


@router.get("", response_model=schemas.ProgressionRead)
async def get_progression(
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.ProgressionRead:
    """Return the active-year progression risk per class, subject, module and teacher."""
    return await progression_service.get_progression(db, current_user.organization_id)
