"""Review fixes of the services behind the module screen (review B1 to B8)."""

import pytest
from joint_lesson_support import add_joint_lesson, seed_joint_pair
from sqlalchemy import select
from test_module_teacher_change import (
    _assignment_id,
    _change,
    _decide,
    _ledger,
    _log_lesson,
    _open_debt,
    _qualify_owner,
    _teacher,
    _two_module_school,
)
from test_module_teachers import MOMENT, _link_id, _own, _second_module, _select

from app import models, schemas
from app.core.exceptions import AppError
from app.scheduler.domain.debt import DebtSettlement
from app.scheduler.domain.demand import ExecutionEntry, ModuleCredit
from app.scheduler.infrastructure.curriculum import sync_curricular_projection
from app.scheduler.infrastructure.models import SchedulerLessonSliceV1
from app.scheduler.infrastructure.progress import load_open_debt, record_execution
from app.services import joint_lesson_service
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


def _joint_group_write(seed, class_b, teacher_id: int) -> schemas.JointLessonGroupWrite:
    return schemas.JointLessonGroupWrite(
        class_ids=[seed.class_.id, class_b.id],
        module_ids=[seed.module.id],
        teacher_id=teacher_id,
    )


async def test_a_joint_teacher_change_moves_the_open_debt_to_the_new_teacher(db_session):
    """B1: the 50 minutes of a joint absence follow the module to the new group teacher."""
    seed, class_b, assignment_b, group = await seed_joint_pair(db_session)
    teacher_a = seed.assignment.teacher_id
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson, _ = await add_joint_lesson(
        db_session, seed, assignment_b, version, stable_key="joint-gap"
    )
    await _log_lesson(db_session, seed, lesson, "OCCURRENCE")
    await _decide(db_session, seed, lesson, models.LessonOccurrenceStatus.GAP)
    assert await _open_debt(db_session, seed) == {teacher_a: 50}
    other = await _teacher(db_session, seed)

    await joint_lesson_service.update_joint_group(
        db_session,
        group.id,
        _joint_group_write(seed, class_b, other.id),
        seed.organization.id,
        seed.membership.id,
    )

    assert await _open_debt(db_session, seed) == {other.id: 50}
    await sync_curricular_projection(db_session, seed.organization.id, seed.year)


async def _two_joint_modules(db_session):
    """A joint pair of classes that share modules 1 and 2, in the catalogue order."""
    seed, class_b, _, group = await seed_joint_pair(db_session)
    second = await _second_module(db_session, seed, minutes=100, order=seed.module.order + 1)
    for class_id in (seed.class_.id, class_b.id):
        await _select(db_session, seed, await _link_id(db_session, seed, class_id), second.id)
    await db_session.execute(
        models.joint_lesson_group_module.insert().values(
            organization_id=seed.organization.id, group_id=group.id, module_id=second.id
        )
    )
    await db_session.commit()
    return seed, class_b, second, group


async def test_swapping_the_order_of_two_joint_modules_in_one_class_is_refused(db_session):
    """B3: the engine needs the same order in every class, so the edit is a 409."""
    seed, _, second, _ = await _two_joint_modules(db_session)

    with pytest.raises(AppError) as refused:
        await _change(
            db_session,
            seed,
            {"module_id": seed.module.id, "order": 1},
            {"module_id": second.id, "order": 0},
        )

    assert refused.value.code == "joint_module_values_differ"
    assert "Module 2 antes de" in refused.value.detail
    assert f"{seed.module.name} antes de Module 2" in refused.value.detail


async def test_the_same_order_in_every_joint_class_is_accepted(db_session):
    seed, class_b, second, _ = await _two_joint_modules(db_session)

    await _change(
        db_session,
        seed,
        {"module_id": seed.module.id, "order": 0},
        {"module_id": second.id, "order": 1},
    )

    assert (
        await db_session.scalar(
            select(models.class_subject_module.c.order).where(
                models.class_subject_module.c.class_subject_link_id
                == await _link_id(db_session, seed),
                models.class_subject_module.c.module_id == second.id,
            )
        )
        == 1
    )


async def test_a_joint_group_over_classes_with_a_different_module_order_is_refused(db_session):
    """B3: create and update compare the relative order of the joint modules."""
    seed, class_b, _, group = await seed_joint_pair(db_session)
    second = await _second_module(db_session, seed, minutes=100, order=seed.module.order + 1)
    link_a = await _link_id(db_session, seed)
    link_b = await _link_id(db_session, seed, class_b.id)
    await _select(db_session, seed, link_a, second.id, order=0)
    await _select(db_session, seed, link_b, second.id, order=1)
    await _own(db_session, seed, link_a, seed.module.id, order=1)
    await _own(db_session, seed, link_b, seed.module.id, order=0)
    await _qualify_owner(db_session, seed)
    write = schemas.JointLessonGroupWrite(
        class_ids=[seed.class_.id, class_b.id],
        module_ids=[seed.module.id, second.id],
        teacher_id=seed.assignment.teacher_id,
    )

    with pytest.raises(AppError) as refused:
        await joint_lesson_service.update_joint_group(
            db_session, group.id, write, seed.organization.id, seed.membership.id
        )

    assert refused.value.code == "joint_module_values_differ"
    await _own(db_session, seed, link_b, second.id, order=0)
    await _own(db_session, seed, link_b, seed.module.id, order=1)
    await joint_lesson_service.update_joint_group(
        db_session, group.id, write, seed.organization.id, seed.membership.id
    )
