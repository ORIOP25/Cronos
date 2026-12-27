"""Queries and summaries of substitutions across several occurrences (B20)."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app import models
from app.scheduler.infrastructure.models import (
    CurricularExecution,
    CurricularExecutionCredit,
)
from app.scheduler.infrastructure.occurrences import (
    _executions_for_occurrences,
    _substitution_summary,
)
from tests._support.scheduler_v1 import seed_v1_assignment

pytestmark = pytest.mark.postgresql

MOMENT = datetime(2026, 9, 22, 10, 0, tzinfo=UTC)


async def test_substitution_queries_filter_requested_occurrences_and_keep_malformed_origins(
    db_session,
):
    seed = await seed_v1_assignment(db_session)
    unusual = models.Module(
        organization_id=seed.organization.id,
        subject_id=seed.subject.id,
        name="Extra",
        required_minutes=600,
        order=1,
    )
    db_session.add(unusual)
    await db_session.flush()
    executions = [
        CurricularExecution(
            organization_id=seed.organization.id,
            assignment_id=seed.assignment.id,
            origin=origin,
            revision=1,
            author_membership_id=seed.membership.id,
            reason="Substituição",
            recorded_at=MOMENT,
            planning_relevant=True,
        )
        for origin in (
            "substitution:1:7",
            "substitution:1:",
            "substitution:10:7",
            "substitution:100:7",
            "substitution:garbage:7",
        )
    ]
    db_session.add_all(executions)
    await db_session.flush()
    credits = {
        executions[0].id: (seed.module.id, 30),
        executions[1].id: (seed.module.id, 11),
        executions[2].id: (unusual.id, 50),
        executions[3].id: (seed.module.id, 99),
        executions[4].id: (seed.module.id, 99),
    }
    db_session.add_all(
        CurricularExecutionCredit(
            organization_id=seed.organization.id,
            execution_id=execution_id,
            module_id=module_id,
            offset_minutes=0,
            delta_minutes=minutes,
        )
        for execution_id, (module_id, minutes) in credits.items()
    )
    await db_session.commit()

    found, totals = await _executions_for_occurrences(db_session, seed.organization.id, [1, 10])

    assert {row.origin for row in found} == {
        "substitution:1:7",
        "substitution:1:",
        "substitution:10:7",
    }
    assert totals == {
        executions[0].id: {seed.module.id: 30},
        executions[1].id: {seed.module.id: 11},
        executions[2].id: {unusual.id: 50},
    }
    assert _substitution_summary(found, totals) == {
        1: {"minutes": 30, "teacher_id": 7, "assignment_id": seed.assignment.id},
        10: {"minutes": 50, "teacher_id": 7, "assignment_id": seed.assignment.id},
    }


async def test_substitution_summary_keeps_negative_reversals_out_of_the_result(db_session):
    seed = await seed_v1_assignment(db_session)
    db_session.add_all(
        [
            CurricularExecution(
                organization_id=seed.organization.id,
                assignment_id=seed.assignment.id,
                origin="substitution:1:7",
                revision=1,
                author_membership_id=seed.membership.id,
                reason="Substituição",
                recorded_at=MOMENT,
                planning_relevant=True,
            ),
            CurricularExecution(
                organization_id=seed.organization.id,
                assignment_id=seed.assignment.id,
                origin="substitution:1:7",
                revision=2,
                author_membership_id=seed.membership.id,
                reason="Reversão",
                recorded_at=MOMENT,
                planning_relevant=True,
            ),
        ]
    )
    await db_session.flush()
    stored = (
        await db_session.scalars(
            select(CurricularExecution)
            .where(CurricularExecution.organization_id == seed.organization.id)
            .order_by(CurricularExecution.revision)
        )
    ).all()
    db_session.add_all(
        [
            CurricularExecutionCredit(
                organization_id=seed.organization.id,
                execution_id=stored[0].id,
                module_id=seed.module.id,
                offset_minutes=0,
                delta_minutes=30,
            ),
            CurricularExecutionCredit(
                organization_id=seed.organization.id,
                execution_id=stored[1].id,
                module_id=seed.module.id,
                offset_minutes=30,
                delta_minutes=-30,
            ),
        ]
    )
    await db_session.commit()

    found, totals = await _executions_for_occurrences(db_session, seed.organization.id, [1])

    assert len(found) == 2
    assert _substitution_summary(found, totals) == {}
