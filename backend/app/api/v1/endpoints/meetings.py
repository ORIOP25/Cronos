"""Endpoints for school meetings with affected lessons and confirmation (W23)."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query

from app import schemas
from app.api import deps
from app.core.exceptions import AppError
from app.services import meeting_service

router = APIRouter()


def _raise_meeting_error(exc: meeting_service.MeetingError) -> None:
    kind = (
        "conflict"
        if exc.code
        in {
            "MEETING_CONFIRMATION_REQUIRED",
            "MEETING_STALE",
        }
        else "bad_request"
    )
    raise AppError(kind=kind, code=exc.code, detail=str(exc)) from exc


@router.get("", response_model=list[schemas.SchoolMeetingRead])
async def read_meetings(
    db: deps.DbSession,
    current_user: deps.AdminActor,
    date_from: Annotated[
        date | None, Query(description="Filtrar reuniões a partir desta data")
    ] = None,
    date_to: Annotated[date | None, Query(description="Filtrar reuniões até a esta data")] = None,
):
    return await meeting_service.list_meetings(
        db,
        organization_id=current_user.organization_id,
        date_from=date_from,
        date_to=date_to,
    )


@router.post(
    "/preview",
    response_model=schemas.MeetingChangePreviewRead,
    responses={409: {"description": "Aulas afetadas mudaram desde a pré-visualização"}},
)
async def preview_meeting_change(
    payload: schemas.MeetingChangePreviewRequest,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    try:
        return await meeting_service.preview_change(
            db, organization_id=current_user.organization_id, data=payload
        )
    except meeting_service.MeetingError as exc:
        _raise_meeting_error(exc)


@router.post(
    "",
    response_model=schemas.SchoolMeetingRead,
    status_code=201,
    responses={
        404: {"description": "Edifício, tipo de cargo ou professor não encontrado"},
        409: {"description": "Confirmação das aulas afetadas necessária"},
    },
)
async def create_meeting(
    payload: schemas.SchoolMeetingCreate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    try:
        return await meeting_service.create_meeting(
            db,
            organization_id=current_user.organization_id,
            data=payload,
            changed_by_membership_id=current_user.membership_id,
        )
    except meeting_service.MeetingError as exc:
        _raise_meeting_error(exc)


@router.patch(
    "/{meeting_id}",
    response_model=schemas.SchoolMeetingRead,
    responses={
        404: {"description": "Reunião não encontrada"},
        409: {"description": "Confirmação das aulas afetadas necessária"},
    },
)
async def update_meeting(
    meeting_id: int,
    payload: schemas.SchoolMeetingUpdate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    try:
        return await meeting_service.update_meeting(
            db,
            organization_id=current_user.organization_id,
            meeting_id=meeting_id,
            data=payload,
            changed_by_membership_id=current_user.membership_id,
        )
    except meeting_service.MeetingError as exc:
        _raise_meeting_error(exc)


@router.delete(
    "/{meeting_id}",
    responses={404: {"description": "Reunião não encontrada"}},
)
async def delete_meeting(
    meeting_id: int,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    await meeting_service.delete_meeting(
        db,
        organization_id=current_user.organization_id,
        meeting_id=meeting_id,
        changed_by_membership_id=current_user.membership_id,
    )
    return {"ok": True}
