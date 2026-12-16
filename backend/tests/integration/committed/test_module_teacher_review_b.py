"""Review fixes of the services behind the module screen (review B1 to B8)."""

import pytest
from test_module_teacher_change import (
    _assignment_id,
    _change,
    _decide,
    _ledger,
    _log_lesson,
    _open_debt,
    _teacher,
    _two_module_school,
)
from test_module_teachers import MOMENT

from app import models
from app.scheduler.domain.debt import DebtSettlement
from app.scheduler.domain.demand import ExecutionEntry, ModuleCredit
from app.scheduler.infrastructure.models import SchedulerLessonSliceV1
from app.scheduler.infrastructure.progress import load_open_debt, record_execution
from tests._support.scheduler_v1 import add_lesson, add_version, lesson_interval

pytestmark = pytest.mark.postgresql

HALF_HOUR = 30


async def _mixed_lesson(db_session, seed, version, module_ids: tuple[int, int], *, hour: int):
    """A past lesson of 60 minutes: 30 of the first module, then 30 of the second."""
    start, end = lesson_interval(seed.year.start_date, hour, 2 * HALF_HOUR)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key=f"mixed-{hour}",
        school_date=seed.year.start_date,
        start=start,
        end=end,
    )
    for index, module_id in enumerate(module_ids):
        db_session.add(
            SchedulerLessonSliceV1(
                organization_id=seed.organization.id,
                school_year_id=seed.year.id,
                lesson_id=lesson.id,
                module_id=module_id,
                offset_minutes=index * HALF_HOUR,
                minutes=HALF_HOUR,
            )
        )
    await db_session.flush()
    return lesson


async def test_a_second_edit_does_not_move_again_the_debt_the_first_owner_keeps(db_session):
    """B2: 30 min of M1 and 30 of M2 in one furo; M2 goes to B, B recovers 30; editing M1 moves nothing."""
    seed, second = await _two_module_school(db_session)
    teacher_a = seed.assignment.teacher_id
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson = await _mixed_lesson(db_session, seed, version, (seed.module.id, second.id), hour=9)
    await _log_lesson(db_session, seed, lesson, "OCCURRENCE")
    await _decide(db_session, seed, lesson, models.LessonOccurrenceStatus.GAP)
    other = await _teacher(db_session, seed)
    await _change(db_session, seed, {"module_id": second.id, "teacher_id": other.id})
    assert await _open_debt(db_session, seed) == {teacher_a: HALF_HOUR, other.id: HALF_HOUR}
    other_assignment = await _assignment_id(db_session, seed, other.id)
    open_by_claim, claim_assignment = await load_open_debt(
        db_session, seed.organization.id, [other_assignment]
    )
    (claim_id,) = open_by_claim
    await record_execution(
        db_session,
        seed.organization.id,
        seed.year.id,
        other_assignment,
        ExecutionEntry(
            "recovery:b",
            1,
            seed.membership.id,
            "given",
            (ModuleCredit(second.id, HALF_HOUR),),
            recorded_at=MOMENT,
        ),
        planning_relevant=True,
        settlements=[DebtSettlement(claim_id, ("recovery:b", 1), HALF_HOUR)],
    )
    assert await _open_debt(db_session, seed) == {teacher_a: HALF_HOUR, other.id: 0}
    ledger = await _ledger(db_session, seed)

    await _change(db_session, seed, {"module_id": seed.module.id, "required_minutes": 1400})

    assert await _ledger(db_session, seed) == ledger
    assert await _open_debt(db_session, seed) == {teacher_a: HALF_HOUR, other.id: 0}
