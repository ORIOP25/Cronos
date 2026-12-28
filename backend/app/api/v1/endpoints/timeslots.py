from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query

from app import schemas
from app.api import deps
from app.core.exceptions import AppError
from app.scheduler.infrastructure import operations
from app.services import grid_version_service, timeslot_service

router = APIRouter()


# --- 1. Ler Timeslots (Usado na página "Horários") ---
@router.get("/", response_model=list[schemas.TimeslotRead])
async def read_timeslots(
    db: deps.DbSession,
    current_user: deps.ActiveActor,
    on_date: Annotated[
        date | None,
        Query(description="Data escolar cuja versão da grelha deve ser usada"),
    ] = None,
    building_id: Annotated[
        int | None,
        Query(description="Edifício cuja grelha deve ser usada; por omissão o primeiro"),
    ] = None,
):
    return await timeslot_service.get_timeslots_by_org(
        db, current_user.organization_id, on_date=on_date, building_id=building_id
    )


# --- 2. Blocos por data (semanas que atravessam a vigência de duas grelhas) ---
@router.get("/range", response_model=schemas.WeekGridVersionsResponse)
async def read_timeslots_range(
    db: deps.DbSession,
    current_user: deps.ActiveActor,
    from_date: Annotated[date, Query(description="Primeira data do intervalo")],
    to_date: Annotated[date, Query(description="Última data do intervalo")],
    building_id: Annotated[
        int | None,
        Query(description="Edifício cuja grelha deve ser usada; por omissão o primeiro"),
    ] = None,
    class_id: Annotated[
        int | None,
        Query(description="Turma: cada dia usa a grelha do edifício onde ela está"),
    ] = None,
):
    organization_id = current_user.organization_id
    try:
        if class_id is not None:
            payload = await operations.class_week_grid_versions(
                db, organization_id, class_id, from_date, to_date
            )
        else:
            payload = await grid_version_service.week_grid_versions(
                db, organization_id, from_date, to_date, building_id=building_id
            )
    except ValueError as exc:
        raise AppError(kind="validation", code="grid_range_invalid", detail=str(exc)) from exc
    return schemas.WeekGridVersionsResponse.model_validate(payload)
