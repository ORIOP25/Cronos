from fastapi import APIRouter

from app import schemas
from app.api import deps
from app.core.exceptions import AppError
from app.services.foundation_service import (
    FoundationAlreadyCompletedError,
    FoundationBreakOverrideError,
    FoundationDraftVersionConflictError,
    FoundationIncompleteDraftError,
    FoundationService,
)
from app.services.settings_service import HolidaySyncError

router = APIRouter(prefix="/foundation", tags=["foundation"])


_FOUNDATION_ERRORS = (
    FoundationAlreadyCompletedError,
    FoundationBreakOverrideError,
    FoundationDraftVersionConflictError,
    FoundationIncompleteDraftError,
    HolidaySyncError,
)


def _foundation_app_error(exc: Exception) -> AppError:
    if isinstance(exc, FoundationDraftVersionConflictError):
        return AppError(
            kind="conflict",
            code="FOUNDATION_DRAFT_VERSION_CONFLICT",
            detail=str(exc),
            public_context={"current_version": exc.current_version},
        )
    if isinstance(exc, FoundationAlreadyCompletedError):
        return AppError(kind="conflict", code="FOUNDATION_ALREADY_COMPLETED", detail=str(exc))
    if isinstance(exc, FoundationIncompleteDraftError):
        return AppError(kind="validation", code="FOUNDATION_INCOMPLETE", detail=str(exc))
    if isinstance(exc, FoundationBreakOverrideError):
        return AppError(
            kind="validation",
            code="FOUNDATION_BREAK_OVERRIDE_UNUSED",
            detail=str(exc),
            public_context={"after_slot": exc.position},
        )
    return AppError(kind="unavailable", code=exc.code, detail=str(exc), public_retryable=True)


@router.get("/status", response_model=schemas.FoundationStatusResponse)
async def get_foundation_status(
    current_user: deps.SessionActor,
    db: deps.DbSession,
):
    service = FoundationService(db)
    return await service.get_status(current_user.organization_id)


@router.get("/draft", response_model=schemas.FoundationDraftRead)
async def get_foundation_draft(
    current_user: deps.FoundationAdminActor,
    db: deps.DbSession,
):
    service = FoundationService(db)
    return await service.get_draft(current_user.organization_id)


@router.put("/draft", response_model=schemas.FoundationDraftRead)
async def save_foundation_draft(
    data: schemas.FoundationDraftWrite,
    current_user: deps.FoundationAdminActor,
    db: deps.DbSession,
):
    service = FoundationService(db)
    try:
        return await service.save_draft(
            current_user.organization_id,
            data,
            membership_id=current_user.membership_id,
        )
    except _FOUNDATION_ERRORS as exc:
        raise _foundation_app_error(exc) from exc


@router.post("/complete", response_model=schemas.FoundationCompleteResponse)
async def complete_foundation(
    command: schemas.FoundationCompleteCommand,
    current_user: deps.FoundationAdminActor,
    db: deps.DbSession,
):
    service = FoundationService(db)
    try:
        return await service.complete_foundation(
            current_user.organization_id,
            command,
            membership_id=current_user.membership_id,
        )
    except _FOUNDATION_ERRORS as exc:
        raise _foundation_app_error(exc) from exc
