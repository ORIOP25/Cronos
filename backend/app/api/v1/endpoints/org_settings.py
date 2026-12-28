"""Endpoints para Configurações da Escola e Calendário Escolar.

Rotas:
  GET    /settings/                          — obtém a configuração da escola
  POST   /settings/                          — cria/atualiza configuração da escola
  GET    /grid-settings/                     — obtém a configuração da grelha horária
  POST   /grid-settings/                     — cria/atualiza configuração da grelha horária
  POST   /grid-settings/regenerate           — guarda e regenera a grelha atomicamente
  GET    /calendar-events/                   — lista eventos do calendário
  POST   /calendar-events/                   — cria evento manual
  DELETE /calendar-events/{event_id}         — elimina evento
"""

from datetime import date
from typing import Annotated, Any

import structlog
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.api import deps
from app.core.exceptions import AppError
from app.core.logging import safe_exception_frames
from app.scheduler.application.contracts import SchedulerTaskDispatcher
from app.services import (
    building_service,
    grid_change_service,
    grid_version_service,
    internship_flow_service,
    settings_service,
)
from app.services.school_year_reset_service import SchoolYearResetService

router = APIRouter()
logger = structlog.get_logger(__name__)

# ==========================================
#  ORGANIZATION SETTINGS
# ==========================================


async def _settings_read(
    db: AsyncSession,
    organization_id: int,
    settings: models.OrganizationSettings | None = None,
) -> schemas.OrganizationSettingsRead:
    loaded, preferred = await settings_service.get_settings_with_preferred_end_date(
        db, organization_id
    )
    if settings is None:
        settings = loaded
    if settings is None:
        raise AppError(
            kind="not_found", code="settings_not_found", detail=settings_service.SETTINGS_NOT_FOUND
        )
    return schemas.OrganizationSettingsRead.model_validate(settings).model_copy(
        update={"preferred_end_date": preferred}
    )


@router.get(
    "/settings/",
    summary="Obter configurações da escola",
)
async def get_org_settings(
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.OrganizationSettingsRead:
    return await _settings_read(db, current_user.organization_id)


@router.post(
    "/settings/",
    summary="Criar ou atualizar configuração da escola",
)
async def upsert_org_settings(
    payload: schemas.OrganizationSettingsUpsert,
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.OrganizationSettingsRead:
    try:
        settings = await settings_service.upsert_settings(
            db,
            current_user.organization_id,
            payload,
            changed_by_membership_id=current_user.membership_id,
        )
        return await _settings_read(db, current_user.organization_id, settings)
    except ValueError as exc:
        raise AppError(kind="validation", code="settings_invalid", detail=str(exc)) from exc
    except settings_service.HolidaySyncError as exc:
        raise AppError(
            kind="unavailable",
            code=exc.code,
            detail=str(exc),
            public_retryable=True,
        ) from exc


@router.get(
    "/settings/schedule-priorities",
    summary="Obter prioridades do horário",
)
async def get_schedule_priorities(
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.SchedulePrioritiesRead:
    priorities = await settings_service.get_schedule_priorities(db, current_user.organization_id)
    if priorities is None:
        raise AppError(
            kind="not_found", code="settings_not_found", detail=settings_service.SETTINGS_NOT_FOUND
        )
    return priorities


@router.put(
    "/settings/schedule-priorities",
    summary="Guardar prioridades do horário",
)
async def update_schedule_priorities(
    payload: dict[str, Any],
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.SchedulePrioritiesRead:
    try:
        data = schemas.SchedulePrioritiesUpdate.model_validate(payload)
    except ValidationError as exc:
        raise AppError(
            kind="validation",
            code="schedule_priorities_invalid",
            detail="Escolha um nível de 0 a 4 em cada critério.",
        ) from exc

    priorities = await settings_service.update_schedule_priorities(
        db,
        current_user.organization_id,
        data,
        changed_by_membership_id=current_user.membership_id,
    )
    if priorities is None:
        raise AppError(
            kind="not_found", code="settings_not_found", detail=settings_service.SETTINGS_NOT_FOUND
        )
    return priorities


@router.get(
    "/settings/class-hours",
    summary="Obter limites de horas das turmas e turnos de almoço",
)
async def get_class_hour_settings(
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.ClassHourSettings:
    return await settings_service.get_class_hour_settings(db, current_user.organization_id)


@router.put(
    "/settings/class-hours",
    summary="Guardar limites de horas das turmas e turnos de almoço",
)
async def replace_class_hour_settings(
    payload: schemas.ClassHourSettings,
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.ClassHourSettings:
    return await settings_service.replace_class_hour_settings(
        db,
        current_user.organization_id,
        payload,
        changed_by_membership_id=current_user.membership_id,
    )


def _require_link_settings(
    settings: schemas.PublicTimetableSettingsRead | None,
) -> schemas.PublicTimetableSettingsRead:
    if settings is None:
        raise AppError(
            kind="not_found", code="settings_not_found", detail=settings_service.SETTINGS_NOT_FOUND
        )
    return settings


@router.get(
    "/settings/public-timetable",
    summary="Obter o estado do horário público das turmas",
)
async def get_public_timetable(
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.PublicTimetableSettingsRead:
    return _require_link_settings(
        await settings_service.get_public_timetable(db, current_user.organization_id)
    )


@router.put(
    "/settings/public-timetable",
    summary="Ligar ou desligar o horário público das turmas",
)
async def update_public_timetable(
    payload: schemas.PublicTimetableSettingsUpdate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.PublicTimetableSettingsRead:
    return _require_link_settings(
        await settings_service.set_public_timetable_enabled(
            db, current_user.organization_id, payload.enabled
        )
    )


@router.post(
    "/settings/public-timetable/regenerate",
    summary="Gerar um novo link para o horário público das turmas",
)
async def regenerate_public_timetable(
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.PublicTimetableSettingsRead:
    return _require_link_settings(
        await settings_service.regenerate_public_timetable_token(db, current_user.organization_id)
    )


@router.get(
    "/settings/free-rooms",
    summary="Obter o estado do link das salas livres",
)
async def get_free_rooms_settings(
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.PublicTimetableSettingsRead:
    return _require_link_settings(
        await settings_service.get_free_rooms(db, current_user.organization_id)
    )


@router.put(
    "/settings/free-rooms",
    summary="Ligar ou desligar o link das salas livres",
)
async def update_free_rooms_settings(
    payload: schemas.PublicTimetableSettingsUpdate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.PublicTimetableSettingsRead:
    return _require_link_settings(
        await settings_service.set_free_rooms_enabled(
            db, current_user.organization_id, payload.enabled
        )
    )


@router.post(
    "/settings/free-rooms/regenerate",
    summary="Gerar um novo link para as salas livres",
)
async def regenerate_free_rooms_settings(
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.PublicTimetableSettingsRead:
    return _require_link_settings(
        await settings_service.regenerate_free_rooms_token(db, current_user.organization_id)
    )


class SoftResetRequest(BaseModel):
    confirm_phrase: str


@router.post(
    "/settings/soft-reset",
    summary="Soft-Reset do Ano Letivo",
)
async def soft_reset_year_endpoint(
    payload: SoftResetRequest,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    if payload.confirm_phrase != "Confirmo":
        raise AppError(
            kind="bad_request",
            code="soft_reset_confirmation_required",
            detail="A frase de confirmação deve ser exatamente 'Confirmo'.",
        )

    try:
        result = await SchoolYearResetService(db).reset_year(
            current_user.organization_id,
            reset_by_membership_id=current_user.membership_id,
        )
        await db.flush()
    except Exception as exc:
        logger.error(
            "school_year_destructive_reset_failed",
            organization_id=current_user.organization_id,
            actor_membership_id=current_user.membership_id,
            error_type=type(exc).__name__,
            exception_frames=safe_exception_frames(exc),
        )
        raise

    logger.info(
        "school_year_destructive_reset_committed",
        organization_id=current_user.organization_id,
        actor_membership_id=current_user.membership_id,
        deleted_rows=result.deleted_rows,
        reset_progress_rows=result.reset_progress_rows,
        new_school_year_id=result.new_school_year_id,
    )
    return {"message": "Soft-reset efetuado com sucesso."}


# ==========================================
#  ORGANIZATION GRID SETTINGS
# ==========================================


async def _validate_grid_building(
    db: AsyncSession, organization_id: int, building_id: int | None
) -> None:
    if building_id is not None:
        await building_service.resolve_building(db, organization_id, building_id)


@router.get(
    "/grid-settings/",
    summary="Obter configurações da grelha horária",
)
async def get_grid_settings(
    db: deps.DbSession,
    current_user: deps.AdminActor,
    building_id: Annotated[
        int | None, Query(description="Edifício da grelha; por omissão o primeiro")
    ] = None,
) -> schemas.OrganizationGridSettingsRead:
    await _validate_grid_building(db, current_user.organization_id, building_id)
    settings = await settings_service.get_grid_settings(db, current_user.organization_id)
    if not settings:
        raise AppError(
            kind="not_found",
            code="grid_settings_not_found",
            detail="Configurações da grelha não encontradas",
        )
    return settings


@router.post(
    "/grid-settings/",
    summary="Criar ou atualizar configuração da grelha horária",
)
async def upsert_grid_settings(
    payload: schemas.OrganizationGridSettingsUpsert,
    db: deps.DbSession,
    current_user: deps.AdminActor,
    building_id: Annotated[
        int | None, Query(description="Edifício da grelha; por omissão o primeiro")
    ] = None,
) -> schemas.OrganizationGridSettingsRead:
    await _validate_grid_building(db, current_user.organization_id, building_id)
    try:
        return await settings_service.upsert_grid_settings(
            db,
            current_user.organization_id,
            payload,
            changed_by_membership_id=current_user.membership_id,
        )
    except ValueError as exc:
        raise AppError(kind="validation", code="grid_settings_invalid", detail=str(exc)) from exc


@router.post(
    "/grid-settings/regenerate",
    summary="Guardar configuração e regenerar grelha atomicamente",
)
async def regenerate_grid_settings(
    payload: schemas.GridConfigurationCommand,
    db: deps.DbSession,
    current_user: deps.AdminActor,
    building_id: Annotated[
        int | None, Query(description="Edifício cuja grelha será regenerada")
    ] = None,
) -> schemas.GridConfigurationResponse:
    try:
        return await settings_service.save_and_regenerate_grid(
            db,
            current_user.organization_id,
            payload,
            current_user.membership_id,
            building_id=building_id,
        )
    except ValueError as exc:
        raise AppError(kind="validation", code="grid_settings_invalid", detail=str(exc)) from exc


@router.get(
    "/grid-configuration/",
    summary="Obter a configuração da grelha visível (versão ativa)",
)
async def get_grid_configuration(
    db: deps.DbSession,
    current_user: deps.AdminActor,
    building_id: Annotated[
        int | None, Query(description="Edifício cuja grelha deve ser usada; por omissão o primeiro")
    ] = None,
) -> schemas.GridConfigurationRead:
    return schemas.GridConfigurationRead.model_validate(
        await grid_version_service.active_grid_configuration(
            db, current_user.organization_id, building_id=building_id
        )
    )


@router.post(
    "/grid-changes/preview",
    summary="Analisar uma alteração da grelha sem escrever dados",
)
async def preview_grid_change(
    payload: schemas.GridChangePreviewRequest,
    db: deps.DbSession,
    current_user: deps.AdminActor,
    building_id: Annotated[
        int | None, Query(description="Edifício cuja grelha será analisada")
    ] = None,
) -> schemas.GridChangePreviewResponse:
    try:
        return await grid_change_service.preview_grid_change(
            db, current_user.organization_id, payload, building_id=building_id
        )
    except grid_change_service.GridChangeError as exc:
        raise AppError(kind="validation", code=exc.code, detail=str(exc)) from exc


@router.post(
    "/grid-changes",
    summary="Propor uma alteração da grelha e iniciar a geração",
)
async def create_grid_change(
    payload: schemas.GridChangeProposeRequest,
    db: deps.DbSession,
    current_user: deps.AdminActor,
    dispatcher: Annotated[SchedulerTaskDispatcher, Depends(deps.get_scheduler_task_dispatcher)],
    building_id: Annotated[
        int | None, Query(description="Edifício cuja grelha será proposta")
    ] = None,
) -> schemas.GridChangeProposalResponse:
    try:
        response = await grid_change_service.propose_grid_change(
            db,
            current_user.organization_id,
            payload,
            membership_id=current_user.membership_id,
            building_id=building_id,
        )
    except grid_change_service.GridChangeError as exc:
        kind = (
            "conflict"
            if exc.code
            in {
                "GRID_CHANGE_STALE",
                "GRID_CHANGE_BLOCKED",
                "GRID_CHANGE_IDEMPOTENCY_CONFLICT",
                "pending_draft_replacement_required",
                "grid_change_requires_published_schedule",
                "grid_change_unavailable",
                "active_job",
            }
            else "validation"
        )
        raise AppError(kind=kind, code=exc.code, detail=str(exc)) from exc

    if not response.created:
        return response

    try:
        dispatcher.dispatch(
            organization_id=current_user.organization_id,
            job_id=response.job_id,
            task_id=f"scheduler-v1-job-{response.job_id}",
        )
    except Exception as dispatch_error:
        logger.exception(
            "scheduler_v1_grid_change_dispatch_failed",
            organization_id=current_user.organization_id,
            job_id=response.job_id,
        )
        raise AppError(
            kind="unavailable",
            code="generation_dispatch_failed",
            detail="A alteração da grelha ficou em fila e será retomada automaticamente.",
            public_context={"job_id": response.job_id},
            public_retryable=True,
        ) from dispatch_error
    return response


@router.get(
    "/grid-changes/pending",
    summary="Obter a proposta de grelha pendente",
)
async def get_pending_grid_change(
    db: deps.DbSession,
    current_user: deps.AdminActor,
    building_id: Annotated[
        int | None, Query(description="Edifício da proposta pendente; por omissão o primeiro")
    ] = None,
) -> schemas.GridChangePendingResponse | None:
    return await grid_change_service.pending_grid_change(
        db, current_user.organization_id, building_id=building_id
    )


# ==========================================
#  SCHOOL CALENDAR EVENTS
# ==========================================


@router.get(
    "/calendar-events/",
    summary="Listar eventos do calendário escolar",
)
async def list_calendar_events(
    db: deps.DbSession,
    current_user: deps.ActiveActor,
    from_date: Annotated[
        date | None, Query(description="Filtrar eventos a partir desta data")
    ] = None,
    to_date: Annotated[date | None, Query(description="Filtrar eventos até a esta data")] = None,
) -> list[schemas.SchoolCalendarEventRead]:
    return await settings_service.list_calendar_events(
        db, current_user.organization_id, from_date, to_date
    )


def _raise_calendar_event_error(exc: Exception) -> None:
    if isinstance(exc, internship_flow_service.InternshipFlowError):
        kind = (
            "conflict"
            if exc.code
            in {
                "CALENDAR_EVENT_CONFIRMATION_REQUIRED",
                "CALENDAR_EVENT_STALE",
            }
            else "bad_request"
        )
        code = exc.code
    else:
        kind = "bad_request"
        code = "calendar_event_invalid"
    raise AppError(kind=kind, code=code, detail=str(exc)) from exc


@router.post(
    "/calendar-events/preview",
    responses={409: {"description": "Evento desatualizado ou não encontrado"}},
    summary="Pré-visualizar as aulas afetadas por um fluxo de estágio",
)
async def preview_calendar_event_change(
    payload: schemas.CalendarEventChangePreviewRequest,
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.CalendarEventChangePreviewRead:
    try:
        return await settings_service.preview_calendar_event_change(
            db, current_user.organization_id, payload
        )
    except internship_flow_service.InternshipFlowError as exc:
        _raise_calendar_event_error(exc)


@router.post(
    "/calendar-events/",
    summary="Criar evento manual (pausa escolar, exames, fluxo de estágio)",
)
async def create_calendar_event(
    payload: schemas.SchoolCalendarEventCreate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.SchoolCalendarEventRead:
    try:
        return await settings_service.create_calendar_event(
            db,
            current_user.organization_id,
            payload,
            changed_by_membership_id=current_user.membership_id,
        )
    except (internship_flow_service.InternshipFlowError, ValueError) as exc:
        _raise_calendar_event_error(exc)


@router.put(
    "/calendar-events/{event_id}",
    responses={
        404: {"description": "Evento não encontrado"},
        409: {"description": "Aulas afetadas mudaram desde a pré-visualização"},
    },
    summary="Editar um fluxo de estágio",
)
async def update_calendar_event(
    event_id: int,
    payload: schemas.SchoolCalendarEventUpdate,
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> schemas.SchoolCalendarEventRead:
    try:
        return await settings_service.update_calendar_event(
            db,
            current_user.organization_id,
            event_id,
            payload,
            changed_by_membership_id=current_user.membership_id,
        )
    except (internship_flow_service.InternshipFlowError, ValueError) as exc:
        _raise_calendar_event_error(exc)


@router.delete(
    "/calendar-events/{event_id}",
    responses={404: {"description": "Evento não encontrado"}},
    summary="Eliminar evento do calendário",
)
async def delete_calendar_event(
    event_id: int,
    db: deps.DbSession,
    current_user: deps.AdminActor,
) -> dict:
    success = await settings_service.delete_calendar_event(
        db,
        current_user.organization_id,
        event_id,
        changed_by_membership_id=current_user.membership_id,
    )
    if not success:
        raise AppError(
            kind="not_found", code="calendar_event_not_found", detail="Evento não encontrado"
        )
    return {"ok": True}
