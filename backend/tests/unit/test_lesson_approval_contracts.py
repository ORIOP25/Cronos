import pytest
from pydantic import ValidationError

from app import models, schemas
from app.scheduler.infrastructure import models as scheduler_models


def test_lesson_log_status_has_approval_states() -> None:
    assert models.LessonLogStatus.SUBMITTED == "SUBMITTED"
    assert models.LessonLogStatus.REJECTED == "REJECTED"


def test_scheduler_lesson_log_status_check_accepts_approval_states() -> None:
    table = scheduler_models.SchedulerLessonLogV1.__table__
    status_check = next(
        constraint
        for constraint in table.constraints
        if constraint.name == "ck_scheduler_lesson_log_v1_status"
    )

    sql = str(status_check.sqltext)
    assert "SUBMITTED" in sql
    assert "REJECTED" in sql


def test_decision_request_accepts_one_lesson_item() -> None:
    request = schemas.LessonApprovalDecisionRequest(
        decision="APPROVE",
        items=[schemas.LessonApprovalItemRef(kind="lesson", id=1)],
    )

    assert request.reason is None
    assert request.items[0].id == 1


def test_decision_request_requires_at_least_one_item() -> None:
    with pytest.raises(ValidationError):
        schemas.LessonApprovalDecisionRequest(decision="APPROVE", items=[])


def test_decision_request_rejects_extra_fields() -> None:
    with pytest.raises(ValidationError):
        schemas.LessonApprovalDecisionRequest(
            decision="APPROVE",
            items=[{"kind": "lesson", "id": 1}],
            teacher_id=2,
        )
