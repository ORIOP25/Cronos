"""Direction timetable export routes: context, history and PDF/ZIP download."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query, Response

from app import schemas
from app.api import deps
from app.services import eschooling_service, export_service

router = APIRouter()


@router.get("/context", response_model=schemas.ExportContextRead)
async def export_context(
    db: deps.DbSession,
    current_user: deps.AdminActor,
    date_from: date | None = None,
    date_to: date | None = None,
) -> schemas.ExportContextRead:
    return await export_service.export_context(
        db,
        current_user.organization_id,
        date_from=date_from,
        date_to=date_to,
    )


@router.get("/history", response_model=list[schemas.ExportHistoryRead])
async def export_history(
    db: deps.DbSession,
    current_user: deps.AdminActor,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> list[schemas.ExportHistoryRead]:
    return await export_service.export_history(db, current_user.organization_id, limit=limit)


@router.get("/eschooling/settings", response_model=schemas.EschoolingSettingsRead)
async def eschooling_settings(
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.EschoolingSettingsRead:
    return await eschooling_service.get_settings(db, current_user.organization_id)


@router.put("/eschooling/settings", response_model=schemas.EschoolingSettingsRead)
async def update_eschooling_settings(
    payload: schemas.EschoolingSettingsUpdate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.EschoolingSettingsRead:
    return await eschooling_service.set_settings(db, current_user.organization_id, payload.enabled)


@router.get("/eschooling/verify", response_model=schemas.EschoolingVerifyRead)
async def eschooling_verify(
    db: deps.DbSession,
    current_user: deps.AdminActor,
    date_from: date | None = None,
    date_to: date | None = None,
) -> schemas.EschoolingVerifyRead:
    return await eschooling_service.verify(
        db,
        current_user.organization_id,
        date_from=date_from,
        date_to=date_to,
    )


@router.post("/eschooling/mark-passed", response_model=schemas.EschoolingMarkPassedRead)
async def eschooling_mark_passed(
    payload: schemas.EschoolingMarkPassedRequest,
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.EschoolingMarkPassedRead:
    return await eschooling_service.mark_passed(
        db,
        current_user.organization_id,
        membership_id=current_user.membership_id,
        payload=payload,
    )


@router.post("/pdf")
async def export_pdf(
    payload: schemas.ExportPdfRequest,
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> Response:
    result = await export_service.export_pdf(
        db,
        current_user.organization_id,
        membership_id=current_user.membership_id,
        payload=payload,
    )
    headers = {
        "Content-Disposition": f'attachment; filename="{result.file_name}"',
        "X-Export-Revision": str(result.revision_number),
        "X-Export-SHA256": result.sha256,
        "X-Export-Unpublished-Warning": "1" if result.unpublished_warning else "0",
        "Cache-Control": "no-store",
    }
    return Response(
        content=result.content,
        media_type=result.media_type,
        headers=headers,
    )
