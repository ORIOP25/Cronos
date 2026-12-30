"""Endpoints for school role types, teacher roles and role parameters."""

from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Query

from app import schemas
from app.api import deps
from app.core.exceptions import AppError
from app.scheduler.infrastructure import publication
from app.scheduler.infrastructure.steady_reads import steady_reads
from app.services import role_service, settings_service

router = APIRouter()
settings_router = APIRouter()
teacher_roles_router = APIRouter()


# ==========================================
#  ROLE TYPES (W21, F3-D31)
# ==========================================


@router.get("", response_model=list[schemas.RoleTypeRead])
async def read_role_types(
    current_user: deps.AdminActor,
    db: deps.DbSession,
):
    return await role_service.list_role_types(db, organization_id=current_user.organization_id)


@router.post("", response_model=schemas.RoleTypeRead, status_code=201)
async def create_role_type(
    payload: schemas.RoleTypeCreate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await role_service.create_role_type(
        db, payload, organization_id=current_user.organization_id
    )


@router.patch(
    "/{role_type_id}",
    response_model=schemas.RoleTypeRead,
    responses={
        404: {"description": "Tipo de cargo não encontrado"},
        409: {"description": "Tipo de sistema ou nome/código repetido"},
    },
)
async def update_role_type(
    role_type_id: int,
    payload: schemas.RoleTypeUpdate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await role_service.update_role_type(
        db, role_type_id, payload, organization_id=current_user.organization_id
    )


@router.delete(
    "/{role_type_id}",
    responses={
        404: {"description": "Tipo de cargo não encontrado"},
        409: {"description": "Tipo de sistema ou em uso"},
    },
)
async def delete_role_type(
    role_type_id: int,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    remove_effect = await role_service.delete_role_type(
        db, role_type_id, organization_id=current_user.organization_id
    )
    return {"message": "Tipo de cargo removido com sucesso", "remove_effect": remove_effect}


# ==========================================
#  ROLE SETTINGS (W19, F3-D32, F3-D33)
# ==========================================


@settings_router.get("", response_model=schemas.RoleSettingsRead)
async def read_role_settings(
    current_user: deps.AdminActor,
    db: deps.DbSession,
):
    return await settings_service.get_role_settings(db, current_user.organization_id)


@settings_router.put("", response_model=schemas.RoleSettingsRead)
async def update_role_settings(
    payload: schemas.RoleSettingsUpdate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await settings_service.update_role_settings(
        db,
        current_user.organization_id,
        payload,
        changed_by_membership_id=current_user.membership_id,
    )


# ==========================================
#  TEACHER ROLES (W21, W23)
# ==========================================


def _authorize_teacher_roles_reader(current_user: deps.Actor, teacher_id: int) -> None:
    is_admin = deps.user_has_admin_capability(current_user)
    if not is_admin and current_user.teacher_id != teacher_id:
        raise AppError(
            kind="forbidden",
            code="access_forbidden",
            detail="Sem permissões para visualizar cargos de outro professor",
        )


def _role_entry_in_visible_period(
    entry: schemas.TeacherRoleWeekEntry,
    week_start: date,
    visible: publication.VisibleUntil,
) -> bool:
    day = entry.date
    if day is None and entry.day_of_week is not None:
        day = week_start + timedelta(days=entry.day_of_week)
    return day is not None and visible.includes(day)


@teacher_roles_router.get(
    "/{teacher_id}/roles",
    response_model=list[schemas.TeacherRoleRead],
    responses={
        403: {"description": "Sem permissões"},
        404: {"description": "Professor não encontrado"},
    },
)
async def read_teacher_roles(
    teacher_id: int,
    db: deps.DbSession,
    current_user: deps.ActiveActor,
):
    _authorize_teacher_roles_reader(current_user, teacher_id)
    return await role_service.list_teacher_roles(
        db, organization_id=current_user.organization_id, teacher_id=teacher_id
    )


@teacher_roles_router.get(
    "/{teacher_id}/roles/week",
    response_model=schemas.TeacherRoleWeekRead,
    responses={
        403: {"description": "Sem permissões"},
        404: {"description": "Professor não encontrado"},
    },
)
async def read_teacher_role_week(
    teacher_id: int,
    week_start: Annotated[
        date, Query(description="Data de início da semana (segunda-feira, YYYY-MM-DD)")
    ],
    db: deps.DbSession,
    current_user: deps.ActiveActor,
):
    _authorize_teacher_roles_reader(current_user, teacher_id)
    async with steady_reads(db):
        is_admin = deps.user_has_admin_capability(current_user)
        visible = (
            None if is_admin else await publication.visible_until(db, current_user.organization_id)
        )
        max_date = visible.published_until if visible is not None and visible.enabled else None
        result = await role_service.teacher_role_week(
            db,
            organization_id=current_user.organization_id,
            teacher_id=teacher_id,
            week_start=week_start,
            max_date=max_date,
        )
    if visible is None or not visible.enabled:
        return result
    entries = [
        entry
        for entry in result.entries
        if _role_entry_in_visible_period(entry, result.week_start, visible)
    ]
    return result.model_copy(update={"entries": entries})


@teacher_roles_router.post(
    "/{teacher_id}/roles",
    response_model=schemas.TeacherRoleRead,
    status_code=201,
    responses={404: {"description": "Professor, cargo ou referência não encontrada"}},
)
async def create_teacher_role(
    teacher_id: int,
    payload: schemas.TeacherRoleCreate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await role_service.create_teacher_role(
        db,
        organization_id=current_user.organization_id,
        teacher_id=teacher_id,
        data=payload,
        changed_by_membership_id=current_user.membership_id,
    )


@teacher_roles_router.patch(
    "/{teacher_id}/roles/{role_id}",
    response_model=schemas.TeacherRoleRead,
    responses={404: {"description": "Cargo do professor não encontrado"}},
)
async def update_teacher_role(
    teacher_id: int,
    role_id: int,
    payload: schemas.TeacherRoleUpdate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await role_service.update_teacher_role(
        db,
        organization_id=current_user.organization_id,
        teacher_id=teacher_id,
        role_id=role_id,
        data=payload,
        changed_by_membership_id=current_user.membership_id,
    )


@teacher_roles_router.delete(
    "/{teacher_id}/roles/{role_id}",
    responses={404: {"description": "Cargo do professor não encontrado"}},
)
async def delete_teacher_role(
    teacher_id: int,
    role_id: int,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    await role_service.delete_teacher_role(
        db,
        organization_id=current_user.organization_id,
        teacher_id=teacher_id,
        role_id=role_id,
        changed_by_membership_id=current_user.membership_id,
    )
    return {"ok": True}
