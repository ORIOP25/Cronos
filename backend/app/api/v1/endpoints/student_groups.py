"""Endpoints for the student groups (S18). Direction only."""

from fastapi import APIRouter

from app import schemas
from app.api import deps
from app.services import student_group_service

router = APIRouter()

_NOT_FOUND = {404: {"description": "Grupo ou recurso não encontrado"}}


@router.get("", response_model=list[schemas.StudentGroupRead])
async def read_student_groups(db: deps.DbSession, current_user: deps.AdminActor):
    return await student_group_service.list_groups(db, current_user.organization_id)


@router.get("/{group_id}", response_model=schemas.StudentGroupRead, responses=_NOT_FOUND)
async def read_student_group(group_id: int, db: deps.DbSession, current_user: deps.AdminActor):
    return await student_group_service.get_group(db, current_user.organization_id, group_id)


@router.post("", response_model=schemas.StudentGroupRead, status_code=201, responses=_NOT_FOUND)
async def create_student_group(
    payload: schemas.StudentGroupWrite,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await student_group_service.create_group(
        db,
        current_user.organization_id,
        payload,
        changed_by_membership_id=current_user.membership_id,
    )


@router.put("/{group_id}", response_model=schemas.StudentGroupRead, responses=_NOT_FOUND)
async def replace_student_group(
    group_id: int,
    payload: schemas.StudentGroupWrite,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await student_group_service.replace_group(
        db,
        current_user.organization_id,
        group_id,
        payload,
        changed_by_membership_id=current_user.membership_id,
    )


@router.delete("/{group_id}", status_code=204, responses=_NOT_FOUND)
async def delete_student_group(group_id: int, db: deps.DbSession, current_user: deps.AdminActor):
    await student_group_service.delete_group(
        db,
        current_user.organization_id,
        group_id,
        changed_by_membership_id=current_user.membership_id,
    )
