"""Public free rooms page: login-free, read-only route behind a secret link."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query, Request

from app import schemas
from app.api import deps
from app.core.exceptions import AppError
from app.core.ratelimit import limiter
from app.services import free_rooms_service
from app.services.free_rooms_service import FreeRoomsDayOutside, FreeRoomsUnavailable

router = APIRouter()

# A whole school can share one IP address, so the default hourly limit is too low.
PUBLIC_FREE_ROOMS_RATE_LIMIT = "300/minute"
UNAVAILABLE_DETAIL = "Este link não está disponível."
DAY_OUTSIDE_DETAIL = "Escolha um dia de hoje a 14 dias."


def _unavailable() -> AppError:
    return AppError(
        kind="not_found", code="free_rooms_unavailable", detail=UNAVAILABLE_DETAIL
    )


def _day_outside() -> AppError:
    return AppError(
        kind="validation", code="free_rooms_day_outside", detail=DAY_OUTSIDE_DETAIL
    )


@router.get(
    "/{token}",
    summary="Salas livres de um dia numa escola",
    responses={404: {"description": UNAVAILABLE_DETAIL}},
)
@limiter.limit(PUBLIC_FREE_ROOMS_RATE_LIMIT)
async def get_free_rooms(
    token: str,
    request: Request,
    db: deps.DbSession,
    day: Annotated[
        date | None, Query(description="Dia (YYYY-MM-DD); por omissão, hoje da escola")
    ] = None,
) -> schemas.FreeRoomsRead:
    try:
        return await free_rooms_service.day_free_rooms(db, token, day)
    except FreeRoomsUnavailable as exc:
        raise _unavailable() from exc
    except FreeRoomsDayOutside as exc:
        raise _day_outside() from exc
