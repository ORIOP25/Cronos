"""Public class timetable: login-free, read-only routes behind a secret link."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query, Request

from app import schemas
from app.api import deps
from app.core.exceptions import AppError
from app.core.ratelimit import limiter
from app.services import public_timetable_service
from app.services.public_timetable_service import PublicClassNotFound, PublicTimetableUnavailable

router = APIRouter()

# A whole school can share one IP address, so the default hourly limit is too low.
PUBLIC_TIMETABLE_RATE_LIMIT = "300/minute"
UNAVAILABLE_DETAIL = "Este link não está disponível."
CLASS_NOT_FOUND_DETAIL = "Esta turma não existe neste horário."


def _unavailable() -> AppError:
    return AppError(
        kind="not_found", code="public_timetable_unavailable", detail=UNAVAILABLE_DETAIL
    )


@router.get(
    "/{token}",
    summary="Resumo público do horário das turmas de uma escola",
    responses={404: {"description": UNAVAILABLE_DETAIL}},
)
@limiter.limit(PUBLIC_TIMETABLE_RATE_LIMIT)
async def get_public_timetable(
    token: str,
    request: Request,
    db: deps.DbSession,
) -> schemas.PublicTimetableRead:
    try:
        return await public_timetable_service.timetable_summary(db, token)
    except PublicTimetableUnavailable as exc:
        raise _unavailable() from exc


@router.get(
    "/{token}/week",
    summary="Semana pública de uma turma: disciplina e sala",
    response_model_exclude_unset=True,
    responses={404: {"description": f"{UNAVAILABLE_DETAIL} / {CLASS_NOT_FOUND_DETAIL}"}},
)
@limiter.limit(PUBLIC_TIMETABLE_RATE_LIMIT)
async def get_public_class_week(
    token: str,
    request: Request,
    db: deps.DbSession,
    class_id: Annotated[int, Query(description="ID da turma")],
    week_start: Annotated[date, Query(description="Segunda-feira da semana (YYYY-MM-DD)")],
) -> list[schemas.PublicWeekSlotRead]:
    try:
        return await public_timetable_service.class_week(db, token, class_id, week_start)
    except PublicTimetableUnavailable as exc:
        raise _unavailable() from exc
    except PublicClassNotFound as exc:
        raise AppError(
            kind="not_found", code="public_class_not_found", detail=CLASS_NOT_FOUND_DETAIL
        ) from exc
