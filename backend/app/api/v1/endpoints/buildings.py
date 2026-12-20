"""School buildings and class building days (F3-D01..D03, F3-D08, F3-D09)."""

from fastapi import APIRouter

from app import schemas
from app.api import deps
from app.services import building_service

router = APIRouter()
class_router = APIRouter()

BUILDING_NOT_FOUND = {404: {"description": "Edifício não encontrado"}}
BUILDING_REMOVE_RESPONSES = {
    **BUILDING_NOT_FOUND,
    409: {"description": "Edifício em uso ou único da escola"},
}
DAY_NOT_FOUND = {404: {"description": "Edifício ou dia da turma não encontrado"}}


@router.get("/", response_model=list[schemas.BuildingRead])
async def read_buildings(
    current_user: deps.ActiveActor,
    db: deps.DbSession,
):
    return await building_service.list_buildings(db, current_user.organization_id)


@router.post("/", response_model=schemas.BuildingRead, status_code=201)
async def create_building(
    payload: schemas.BuildingCreate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await building_service.create_building(
        db,
        payload,
        current_user.organization_id,
        changed_by_membership_id=current_user.membership_id,
    )


async def _update_building(
    building_id: int,
    payload: schemas.BuildingUpdate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await building_service.update_building(
        db,
        building_id,
        payload,
        current_user.organization_id,
        changed_by_membership_id=current_user.membership_id,
    )


@router.patch("/{building_id}", response_model=schemas.BuildingRead, responses=BUILDING_NOT_FOUND)
async def update_building(
    building_id: int,
    payload: schemas.BuildingUpdate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await _update_building(building_id, payload, db, current_user)


@router.put("/{building_id}", response_model=schemas.BuildingRead, responses=BUILDING_NOT_FOUND)
async def replace_building(
    building_id: int,
    payload: schemas.BuildingUpdate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await _update_building(building_id, payload, db, current_user)


@router.delete("/{building_id}", responses=BUILDING_REMOVE_RESPONSES)
async def delete_building(
    building_id: int,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    remove_effect = await building_service.delete_building(
        db,
        building_id,
        current_user.organization_id,
        changed_by_membership_id=current_user.membership_id,
    )
    return {"message": "Edifício removido com sucesso", "remove_effect": remove_effect}


@class_router.get(
    "/{class_id}/building-days/",
    response_model=list[schemas.ClassBuildingDayRead],
    responses=DAY_NOT_FOUND,
)
async def read_class_building_days(
    class_id: int,
    current_user: deps.ActiveActor,
    db: deps.DbSession,
):
    return await building_service.list_class_building_days(
        db, current_user.organization_id, class_id
    )


@class_router.post(
    "/{class_id}/building-days/",
    response_model=schemas.ClassBuildingDayRead,
    status_code=201,
    responses=DAY_NOT_FOUND,
)
async def create_class_building_day(
    class_id: int,
    payload: schemas.ClassBuildingDayCreate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await building_service.create_class_building_day(
        db,
        current_user.organization_id,
        class_id,
        payload,
        changed_by_membership_id=current_user.membership_id,
    )


async def _update_class_building_day(
    class_id: int,
    day_id: int,
    payload: schemas.ClassBuildingDayUpdate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await building_service.update_class_building_day(
        db,
        current_user.organization_id,
        class_id,
        day_id,
        payload,
        changed_by_membership_id=current_user.membership_id,
    )


@class_router.patch(
    "/{class_id}/building-days/{day_id}",
    response_model=schemas.ClassBuildingDayRead,
    responses=DAY_NOT_FOUND,
)
async def update_class_building_day(
    class_id: int,
    day_id: int,
    payload: schemas.ClassBuildingDayUpdate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await _update_class_building_day(class_id, day_id, payload, db, current_user)


@class_router.put(
    "/{class_id}/building-days/{day_id}",
    response_model=schemas.ClassBuildingDayRead,
    responses=DAY_NOT_FOUND,
)
async def replace_class_building_day(
    class_id: int,
    day_id: int,
    payload: schemas.ClassBuildingDayUpdate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await _update_class_building_day(class_id, day_id, payload, db, current_user)


@class_router.delete(
    "/{class_id}/building-days/{day_id}",
    responses=DAY_NOT_FOUND,
)
async def delete_class_building_day(
    class_id: int,
    day_id: int,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    remove_effect = await building_service.delete_class_building_day(
        db,
        current_user.organization_id,
        class_id,
        day_id,
        changed_by_membership_id=current_user.membership_id,
    )
    return {
        "message": "Dia da turma no edifício removido com sucesso",
        "remove_effect": remove_effect,
    }
