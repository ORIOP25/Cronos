from fastapi import APIRouter

from app.api import deps
from app.services import teacher_service

router = APIRouter()


@router.get("/availability-heatmap")
async def get_availability_heatmap(
    db: deps.DbSession,
    current_user: deps.ActiveActor,
):
    return await teacher_service.get_availability_heatmap(db, current_user.organization_id)
