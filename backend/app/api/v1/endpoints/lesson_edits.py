"""Lessons moved, created and removed by hand (F5-D09). Direction only."""

from datetime import UTC, date, datetime, time
from typing import Annotated

from fastapi import APIRouter, Query

from app import schemas
from app.api import deps
from app.scheduler.infrastructure import manual_edit

router = APIRouter()

_CONFLICT = {409: {"description": "A aula mudou, está bloqueada ou não pode ficar aí"}}


def _now() -> datetime:
    return datetime.now(UTC)


@router.get(
    "",
    response_model=list[schemas.LessonEditRead],
    summary="Últimas mudanças feitas à mão no horário publicado",
)
async def read_lesson_edits(db: deps.DbSession, current_user: deps.AdminActor):
    return await manual_edit.list_edits(db, current_user.organization_id, now_utc=_now())


@router.get(
    "/places",
    response_model=schemas.LessonPlacesRead,
    responses=_CONFLICT,
    summary="Os tempos de uma semana onde uma aula pode ficar, e porque não",
)
async def read_lesson_places(
    lesson_id: Annotated[int, Query(gt=0)],
    week_start: date,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await manual_edit.lesson_places(
        db, current_user.organization_id, lesson_id, week_start=week_start, now_utc=_now()
    )


@router.get(
    "/offers",
    response_model=list[schemas.LessonOfferRead],
    responses=_CONFLICT,
    summary="As disciplinas com horas por dar para uma hora vazia da turma",
)
async def read_class_offers(
    class_id: Annotated[int, Query(gt=0)],
    date: date,
    start_time: time,
    end_time: time,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await manual_edit.class_offers(
        db,
        current_user.organization_id,
        class_id=class_id,
        day=date,
        start_time=start_time,
        end_time=end_time,
        now_utc=_now(),
    )


@router.get(
    "/week-offers",
    response_model=list[schemas.LessonWeekOfferSlotRead],
    responses=_CONFLICT,
    summary="As ofertas de todas as horas vazias de uma semana da turma",
)
async def read_week_offers(
    class_id: Annotated[int, Query(gt=0)],
    week_start: date,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    return await manual_edit.week_offers(
        db,
        current_user.organization_id,
        class_id=class_id,
        week_start=week_start,
        now_utc=_now(),
    )


@router.post(
    "/move", response_model=schemas.LessonEditResult, responses=_CONFLICT, summary="Mover uma aula"
)
async def move_lesson(
    payload: schemas.LessonMoveRequest, db: deps.DbSession, current_user: deps.AdminActor
):
    return await manual_edit.move_lesson(
        db,
        current_user.organization_id,
        payload,
        membership_id=current_user.membership_id,
        now_utc=_now(),
    )


@router.post(
    "/create",
    response_model=schemas.LessonEditResult,
    status_code=201,
    responses=_CONFLICT,
    summary="Criar uma aula com horas por dar",
)
async def create_lesson(
    payload: schemas.LessonCreateRequest, db: deps.DbSession, current_user: deps.AdminActor
):
    return await manual_edit.create_lesson(
        db,
        current_user.organization_id,
        payload,
        membership_id=current_user.membership_id,
        now_utc=_now(),
    )


@router.post(
    "/remove",
    response_model=schemas.LessonEditResult,
    responses=_CONFLICT,
    summary="Remover uma aula: as horas voltam a por colocar",
)
async def remove_lesson(
    payload: schemas.LessonShown, db: deps.DbSession, current_user: deps.AdminActor
):
    return await manual_edit.remove_lesson(
        db,
        current_user.organization_id,
        payload,
        membership_id=current_user.membership_id,
        now_utc=_now(),
    )


@router.post(
    "/{edit_id}/undo",
    response_model=schemas.LessonEditResult,
    responses=_CONFLICT,
    summary="Desfazer a última mudança de uma aula",
)
async def undo_lesson_edit(edit_id: int, db: deps.DbSession, current_user: deps.AdminActor):
    return await manual_edit.undo_edit(
        db,
        current_user.organization_id,
        edit_id,
        membership_id=current_user.membership_id,
        now_utc=_now(),
    )
