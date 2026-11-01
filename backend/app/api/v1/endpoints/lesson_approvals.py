from datetime import UTC, datetime

from fastapi import APIRouter

from app import schemas
from app.api import deps
from app.core.exceptions import AppError
from app.scheduler.infrastructure.operations import OperationsError
from app.services import lesson_approval_service

router = APIRouter()

_ERROR_KINDS = {400: "bad_request", 403: "forbidden", 404: "not_found", 409: "conflict"}


def _raise_operations_error(exc: OperationsError) -> None:
    raise AppError(
        kind=_ERROR_KINDS.get(exc.status_code, "validation"),
        code=exc.code,
        detail=str(exc),
    ) from exc


@router.get(
    "/",
    response_model=list[schemas.LessonApprovalRead],
    summary="Aulas enviadas pelos professores à espera de aprovação",
)
async def list_lesson_approvals(db: deps.DbSession, current_user: deps.AdminActor):
    return await lesson_approval_service.list_pending(db, current_user.organization_id)


@router.post(
    "/decisions",
    response_model=schemas.LessonApprovalDecisionResponse,
    summary="Aprovar ou rejeitar aulas (tudo ou nada)",
)
async def decide_lesson_approvals(
    request: schemas.LessonApprovalDecisionRequest,
    db: deps.DbSession,
    current_user: deps.AdminActor,
):
    try:
        decided = await lesson_approval_service.decide(
            db,
            current_user.organization_id,
            membership_id=current_user.membership_id,
            request=request,
            now_utc=datetime.now(UTC),
        )
    except OperationsError as exc:
        _raise_operations_error(exc)
    return schemas.LessonApprovalDecisionResponse(decided=decided)
