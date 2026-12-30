from datetime import UTC, date, datetime
from typing import Annotated

import structlog
from fastapi import APIRouter, Query, Request

from app import schemas
from app.api import deps
from app.core.exceptions import AppError
from app.core.ratelimit import limiter
from app.scheduler.infrastructure import operations, publication
from app.scheduler.infrastructure.steady_reads import steady_reads
from app.services import schedule_service

router = APIRouter()
logger = structlog.get_logger(__name__)
ERR_TEACHER_PROFILE_REQUIRED = "Professor sem perfil associado"
ERR_TEACHER_OWN_SCHEDULE_ONLY = "Professor só pode consultar o próprio horário"
ERR_TEACHER_HORIZON_NOT_FOUND = "Não existe horizonte semanal configurado para a organização"
ERR_PROPOSAL_PREVIEW_FORBIDDEN = "Só a direção pode ver a proposta pendente."
ERR_PROPOSAL_NOT_FOUND = "Proposta não encontrada."


def _raise_schedule_error(status_code: int, code: str, detail: str) -> None:
    kind = {
        400: "bad_request",
        403: "forbidden",
        404: "not_found",
        422: "validation",
    }.get(status_code, "bad_request")
    raise AppError(kind=kind, code=code, detail=detail)


WEEK_FILTER_REQUIRED_MSG = "Indique class_id, teacher_id ou room_id para filtrar o horário."
WEEK_SCHEDULE_RATE_LIMIT = "60/minute;600/hour"
OPERATIONAL_BLOCK_NOT_FOUND_MESSAGE = "Bloco operacional não encontrado."


def _slot_in_visible_period(slot: dict, visible: publication.VisibleUntil) -> bool:
    value = slot.get("date")
    if value is None:
        return False
    day = value if isinstance(value, date) else date.fromisoformat(str(value))
    return visible.includes(day)


async def _day_is_visible(db: deps.DbSession, organization_id: int, day: date) -> bool:
    visible = await publication.visible_until(db, organization_id)
    return visible.includes(day)


@router.get(
    "/me/horizon",
    response_model=schemas.TeacherScheduleHorizonRead,
    responses={
        403: {"description": ERR_TEACHER_OWN_SCHEDULE_ONLY},
        404: {"description": ERR_TEACHER_HORIZON_NOT_FOUND},
    },
    summary="Metadados de horizonte semanal para o professor autenticado",
)
@limiter.limit("300/hour")
async def get_teacher_schedule_horizon(
    request: Request,
    db: deps.DbSession,
    current_user: deps.ActiveActor,
):
    if not deps.user_has_teacher_capability(current_user):
        _raise_schedule_error(403, "teacher_schedule_forbidden", ERR_TEACHER_OWN_SCHEDULE_ONLY)
    if current_user.teacher_id is None:
        _raise_schedule_error(403, "teacher_profile_required", ERR_TEACHER_PROFILE_REQUIRED)

    horizon_payload = await schedule_service.teacher_schedule_horizon(
        db, current_user.organization_id
    )
    if horizon_payload is None:
        _raise_schedule_error(404, "teacher_horizon_not_found", ERR_TEACHER_HORIZON_NOT_FOUND)

    return horizon_payload


@router.get(
    "/week",
    response_model=list[schemas.WeekSlotRead],
    responses={
        400: {"description": WEEK_FILTER_REQUIRED_MSG},
        403: {"description": ERR_TEACHER_OWN_SCHEDULE_ONLY},
        429: {"description": "Limite temporário de proteção do endpoint excedido."},
    },
    summary="Horário de uma semana (turma, professor ou sala)",
)
@limiter.limit(WEEK_SCHEDULE_RATE_LIMIT)
async def get_week_schedule(
    week_start: Annotated[
        date, Query(description="Data de início da semana (segunda-feira, YYYY-MM-DD)")
    ],
    request: Request,
    db: deps.DbSession,
    current_user: deps.ActiveActor,
    class_id: Annotated[int | None, Query(description="ID da turma")] = None,
    teacher_id: Annotated[int | None, Query(description="ID do professor")] = None,
    room_id: Annotated[int | None, Query(description="ID da sala (apenas direção)")] = None,
    proposal_id: Annotated[
        int | None,
        Query(description="ID de proposta pendente a pré-visualizar (apenas direção, só leitura)"),
    ] = None,
):
    """Retorna os slots da semana indicada, enriquecidos com o estado de ocorrência para dias passados."""
    effective_class_id = class_id
    effective_teacher_id = teacher_id
    is_admin = deps.user_has_admin_capability(current_user)
    is_teacher = deps.user_has_teacher_capability(current_user)

    if not is_admin and not is_teacher:
        _raise_schedule_error(403, "teacher_schedule_forbidden", ERR_TEACHER_OWN_SCHEDULE_ONLY)

    if proposal_id is not None and not is_admin:
        _raise_schedule_error(403, "proposal_preview_forbidden", ERR_PROPOSAL_PREVIEW_FORBIDDEN)

    if is_teacher and not is_admin:
        if current_user.teacher_id is None:
            _raise_schedule_error(403, "teacher_profile_required", ERR_TEACHER_PROFILE_REQUIRED)
        if class_id is not None:
            _raise_schedule_error(403, "teacher_schedule_forbidden", ERR_TEACHER_OWN_SCHEDULE_ONLY)
        if room_id is not None:
            _raise_schedule_error(403, "teacher_schedule_forbidden", ERR_TEACHER_OWN_SCHEDULE_ONLY)
        if teacher_id is not None and teacher_id != current_user.teacher_id:
            _raise_schedule_error(403, "teacher_schedule_forbidden", ERR_TEACHER_OWN_SCHEDULE_ONLY)
        effective_teacher_id = current_user.teacher_id

    if effective_class_id is None and effective_teacher_id is None and room_id is None:
        _raise_schedule_error(400, "week_filter_required", WEEK_FILTER_REQUIRED_MSG)

    async with steady_reads(db):
        try:
            v1_slots = await operations.week_schedule(
                db,
                current_user.organization_id,
                week_start=week_start,
                class_id=effective_class_id,
                teacher_id=effective_teacher_id,
                room_id=room_id,
                proposal_id=proposal_id,
            )
        except operations.ProposalPreviewNotFound:
            _raise_schedule_error(404, "proposal_not_found", ERR_PROPOSAL_NOT_FOUND)
        slots = v1_slots or []
        if not is_admin:
            visible = await publication.visible_until(db, current_user.organization_id)
            if visible.enabled:
                slots = [slot for slot in slots if _slot_in_visible_period(slot, visible)]
        return slots


LESSON_LOG_ACCESS_DENIED = "Acesso negado."
LESSON_LOG_OTHER_TEACHER_DENIED = "Nao pode alterar registos de outros professores."


def _require_lesson_log_actor(current_user: deps.Actor) -> bool:
    """Return whether the actor is an admin, rejecting unsupported capabilities."""
    is_admin = deps.user_has_admin_capability(current_user)
    if not is_admin and not deps.user_has_teacher_capability(current_user):
        _raise_schedule_error(403, "lesson_log_access_denied", LESSON_LOG_ACCESS_DENIED)
    return is_admin


def _authorize_lesson_log_teacher(
    current_user: deps.Actor,
    *,
    block_teacher_id: int,
    is_admin: bool,
) -> None:
    """Restrict teacher-only actors to blocks assigned to their teacher profile."""
    if not is_admin and block_teacher_id != current_user.teacher_id:
        _raise_schedule_error(403, "lesson_log_teacher_mismatch", LESSON_LOG_OTHER_TEACHER_DENIED)


@router.put(
    "/operational-blocks/{operational_block_id}/log",
    response_model=schemas.LessonLogRead,
    summary="Registar execucao de bloco operacional",
)
async def upsert_operational_lesson_log(
    operational_block_id: int,
    payload: schemas.LessonLogCreate,
    db: deps.DbSession,
    current_user: deps.ActiveActor,
):
    is_admin = _require_lesson_log_actor(current_user)

    block = await operations.active_operational_block(
        db, current_user.organization_id, operational_block_id
    )
    if not is_admin and not await _day_is_visible(db, current_user.organization_id, block.date):
        raise operations.OperationsError(
            "operational_block_not_found",
            OPERATIONAL_BLOCK_NOT_FOUND_MESSAGE,
            status_code=404,
        )
    _authorize_lesson_log_teacher(
        current_user,
        block_teacher_id=block.teacher_id,
        is_admin=is_admin,
    )

    return await operations.record_operational_lesson_log(
        db,
        current_user.organization_id,
        membership_id=current_user.membership_id,
        operational_block_id=operational_block_id,
        payload=payload,
        now_utc=datetime.now(UTC),
        requires_approval=not is_admin,
        enforce_switches=True,
    )


@router.put(
    "/lessons/{lesson_id}/log",
    response_model=schemas.SchedulerV1LessonLogResponse,
    summary="Registar execucao ou ocorrencia de uma aula do horario v1",
)
async def upsert_scheduler_v1_lesson_log(
    lesson_id: int,
    payload: schemas.SchedulerV1LessonLogRequest,
    db: deps.DbSession,
    current_user: deps.ActiveActor,
):
    is_admin = _require_lesson_log_actor(current_user)
    context = await operations.lesson_context(db, current_user.organization_id, lesson_id)
    if not is_admin and not await _day_is_visible(
        db, current_user.organization_id, context.lesson.school_date
    ):
        raise operations.OperationsError(
            "scheduler_lesson_not_found",
            operations.LESSON_NOT_FOUND_MESSAGE,
            status_code=404,
        )
    _authorize_lesson_log_teacher(
        current_user,
        block_teacher_id=context.teacher_id,
        is_admin=is_admin,
    )
    return await operations.record_lesson_log(
        db,
        current_user.organization_id,
        membership_id=current_user.membership_id,
        lesson_id=lesson_id,
        status=payload.status,
        summary=payload.summary,
        notes=payload.notes,
        now_utc=datetime.now(UTC),
        planning_relevant=payload.status == "OCCURRENCE",
        absent_class_ids=payload.absent_class_ids,
        requires_approval=not is_admin,
        enforce_switches=True,
    )
