"""Endpoints for the school rules with dates (F4-D17..D25). Direction only."""

from fastapi import APIRouter

from app import schemas
from app.api import deps
from app.services import school_rule_service

router = APIRouter()

_NOT_FOUND = {404: {"description": "Regra ou destinatário não encontrado"}}


@router.get("", response_model=list[schemas.SchoolRuleDetail])
async def read_school_rules(db: deps.DbSession, current_user: deps.AdminActor):
    return await school_rule_service.list_rules(db, current_user.organization_id)


@router.post("/preview", response_model=schemas.SchoolRulePreviewRead, responses=_NOT_FOUND)
async def preview_school_rule(
    payload: schemas.SchoolRulePreviewRequest,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await school_rule_service.preview_rule(db, current_user.organization_id, payload)


@router.post("", response_model=schemas.SchoolRuleDetail, status_code=201, responses=_NOT_FOUND)
async def create_school_rule(
    payload: schemas.SchoolRuleCreate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await school_rule_service.create_rule(
        db,
        current_user.organization_id,
        payload,
        changed_by_membership_id=current_user.membership_id,
    )


@router.put("/{rule_id}", response_model=schemas.SchoolRuleDetail, responses=_NOT_FOUND)
async def replace_school_rule(
    rule_id: int,
    payload: schemas.SchoolRuleUpdate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await school_rule_service.replace_rule(
        db,
        current_user.organization_id,
        rule_id,
        payload,
        changed_by_membership_id=current_user.membership_id,
    )


@router.patch("/{rule_id}/status", response_model=schemas.SchoolRuleDetail, responses=_NOT_FOUND)
async def set_school_rule_status(
    rule_id: int,
    payload: schemas.SchoolRuleStatusUpdate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await school_rule_service.set_rule_status(
        db,
        current_user.organization_id,
        rule_id,
        payload.status,
        changed_by_membership_id=current_user.membership_id,
    )


@router.delete("/{rule_id}", responses=_NOT_FOUND)
async def delete_school_rule(
    rule_id: int,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    await school_rule_service.delete_rule(
        db,
        current_user.organization_id,
        rule_id,
        changed_by_membership_id=current_user.membership_id,
    )
    return {"ok": True}
