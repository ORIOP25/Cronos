"""Each module of a class can have its own teacher, hours and order (F1-D06 to D10).

An empty value inherits the subject link teacher and the catalogue hours and order,
so a school that sets nothing keeps exactly its plan (R17).
"""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select, update

from app import models
from app.scheduler.domain.demand import ExecutionEntry, ModuleCredit
from app.scheduler.domain.projection import ModuleRequirement
from app.scheduler.infrastructure.curriculum import sync_curricular_projection
from app.scheduler.infrastructure.models import CurricularAssignment, CurricularRequirement
from app.scheduler.infrastructure.progress import (
    load_executed_minutes,
    load_planning_requirements,
    record_execution,
)
from tests._support.db_fixtures import create_teacher_profile
from tests._support.scheduler_v1 import add_class_sharing_subject, seed_generatable_school

pytestmark = pytest.mark.postgresql

MOMENT = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)
CSM = models.class_subject_module


async def _second_module(db_session, seed, *, minutes: int = 100, order: int = 1) -> models.Module:
    module = models.Module(
        organization_id=seed.organization.id,
        subject_id=seed.subject.id,
        name="Module 2",
        required_minutes=minutes,
        order=order,
    )
    db_session.add(module)
    await db_session.flush()
    return module


async def _link_id(db_session, seed, class_id: int | None = None) -> int:
    return await db_session.scalar(
        select(models.ClassSubjectLink.id).where(
            models.ClassSubjectLink.organization_id == seed.organization.id,
            models.ClassSubjectLink.class_id == (class_id or seed.class_.id),
            models.ClassSubjectLink.subject_id == seed.subject.id,
        )
    )


async def _select(db_session, seed, link_id: int, module_id: int, **own) -> None:
    await db_session.execute(
        CSM.insert().values(
            organization_id=seed.organization.id,
            class_subject_link_id=link_id,
            module_id=module_id,
            **own,
        )
    )


async def _own(db_session, seed, link_id: int, module_id: int, **own) -> None:
    await db_session.execute(
        update(CSM)
        .where(
            CSM.c.organization_id == seed.organization.id,
            CSM.c.class_subject_link_id == link_id,
            CSM.c.module_id == module_id,
        )
        .values(**own)
    )


async def _sync(db_session, seed) -> None:
    await sync_curricular_projection(db_session, seed.organization.id, seed.year)
    await db_session.flush()


async def _rows(db_session, seed, class_id: int | None = None):
    """Requirement rows per teacher: module -> (sequence, minutes, planned)."""
    rows = await db_session.execute(
        select(
            CurricularAssignment.teacher_id,
            CurricularRequirement.module_id,
            CurricularRequirement.sequence,
            CurricularRequirement.required_minutes,
            CurricularRequirement.planned,
        )
        .join(
            CurricularRequirement,
            CurricularRequirement.assignment_id == CurricularAssignment.id,
        )
        .where(
            CurricularAssignment.organization_id == seed.organization.id,
            CurricularAssignment.class_id == (class_id or seed.class_.id),
        )
    )
    result: dict[int, dict[int, tuple[int, int, bool]]] = {}
    for teacher_id, module_id, sequence, minutes, planned in rows:
        result.setdefault(teacher_id, {})[module_id] = (sequence, minutes, planned)
    return result


async def _credit(db_session, seed, assignment_id: int, module_id: int, minutes: int, key: str):
    await record_execution(
        db_session,
        seed.organization.id,
        seed.year.id,
        assignment_id,
        ExecutionEntry(
            key,
            1,
            seed.membership.id,
            "given",
            (ModuleCredit(module_id, minutes),),
            recorded_at=MOMENT,
        ),
        planning_relevant=True,
    )


async def _assignment_id(db_session, seed, teacher_id: int) -> int:
    return await db_session.scalar(
        select(CurricularAssignment.id).where(
            CurricularAssignment.organization_id == seed.organization.id,
            CurricularAssignment.class_id == seed.class_.id,
            CurricularAssignment.teacher_id == teacher_id,
        )
    )


async def test_empty_values_inherit_the_link_teacher_the_catalogue_hours_and_order(db_session):
    seed = await seed_generatable_school(db_session, module_minutes=1500)
    second = await _second_module(db_session, seed, minutes=900)
    await _select(db_session, seed, await _link_id(db_session, seed), second.id)
    await _sync(db_session, seed)

    teacher = seed.assignment.teacher_id
    assert await _rows(db_session, seed) == {
        teacher: {seed.module.id: (1, 1500, True), second.id: (2, 900, True)}
    }


async def test_the_same_module_keeps_the_hours_of_each_class(db_session):
    """R02: 25 hours in one class and 50 in another, in the plan and in the progress."""
    seed = await seed_generatable_school(db_session, module_minutes=1500)
    other_class, other_assignment, other_link = await add_class_sharing_subject(
        db_session, seed, name="B", module_minutes=1500
    )
    await _own(db_session, seed, other_link.id, seed.module.id, required_minutes=3000)
    await _sync(db_session, seed)

    teacher = seed.assignment.teacher_id
    assert (await _rows(db_session, seed))[teacher] == {seed.module.id: (1, 1500, True)}
    assert (await _rows(db_session, seed, other_class.id))[teacher] == {
        seed.module.id: (1, 3000, True)
    }

    await _credit(db_session, seed, seed.assignment.id, seed.module.id, 600, "lesson:a")
    await _credit(db_session, seed, other_assignment.id, seed.module.id, 900, "lesson:b")
    ids = [seed.assignment.id, other_assignment.id]
    planning, executed = await load_planning_requirements(db_session, seed.organization.id, ids)
    assert planning == {
        seed.assignment.id: (ModuleRequirement(seed.module.id, 1, 1500),),
        other_assignment.id: (ModuleRequirement(seed.module.id, 1, 3000),),
    }
    assert executed == {
        seed.assignment.id: {seed.module.id: 600},
        other_assignment.id: {seed.module.id: 900},
    }


async def test_swapping_two_modules_in_one_class_leaves_the_other_class_alone(db_session):
    """R24: the sequences swap in a single sync and no uniqueness error stops it."""
    seed = await seed_generatable_school(db_session, module_minutes=100)
    second = await _second_module(db_session, seed)
    link = await _link_id(db_session, seed)
    other_class, _, other_link = await add_class_sharing_subject(
        db_session, seed, name="B", module_minutes=100
    )
    await _select(db_session, seed, link, second.id)
    await _select(db_session, seed, other_link.id, second.id)
    await _sync(db_session, seed)
    other_before = await _rows(db_session, seed, other_class.id)

    await _own(db_session, seed, link, seed.module.id, order=1)
    await _own(db_session, seed, link, second.id, order=0)
    await _sync(db_session, seed)

    teacher = seed.assignment.teacher_id
    assert (await _rows(db_session, seed))[teacher] == {
        seed.module.id: (2, 100, True),
        second.id: (1, 100, True),
    }
    assert await _rows(db_session, seed, other_class.id) == other_before


async def test_each_module_is_planned_by_its_own_teacher(db_session):
    seed = await seed_generatable_school(db_session, module_minutes=100)
    second = await _second_module(db_session, seed)
    other = await create_teacher_profile(db_session, organization_id=seed.organization.id)
    await _select(
        db_session, seed, await _link_id(db_session, seed), second.id, teacher_id=other.id
    )
    await _sync(db_session, seed)

    assert await _rows(db_session, seed) == {
        seed.assignment.teacher_id: {seed.module.id: (1, 100, True)},
        other.id: {second.id: (2, 100, True)},
    }


async def test_the_new_owner_plans_the_hours_the_old_teacher_did_not_give(db_session):
    seed = await seed_generatable_school(db_session, module_minutes=100)
    second = await _second_module(db_session, seed)
    link = await _link_id(db_session, seed)
    await _select(db_session, seed, link, second.id)
    await _sync(db_session, seed)
    await _credit(db_session, seed, seed.assignment.id, second.id, 40, "lesson:a")

    other = await create_teacher_profile(db_session, organization_id=seed.organization.id)
    await _own(db_session, seed, link, second.id, teacher_id=other.id)
    await _sync(db_session, seed)

    assert await _rows(db_session, seed) == {
        seed.assignment.teacher_id: {
            seed.module.id: (1, 100, True),
            second.id: (2, 100, False),
        },
        other.id: {second.id: (2, 60, True)},
    }
    given = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert given[seed.assignment.id][second.id] == 40


async def test_a_module_with_no_minutes_left_for_the_new_teacher_makes_no_requirement(db_session):
    """W22: nothing is left to plan, so the new teacher gets no requirement and no assignment."""
    seed = await seed_generatable_school(db_session, module_minutes=100)
    second = await _second_module(db_session, seed)
    link = await _link_id(db_session, seed)
    await _select(db_session, seed, link, second.id)
    await _sync(db_session, seed)
    await _credit(db_session, seed, seed.assignment.id, second.id, 100, "lesson:a")

    other = await create_teacher_profile(db_session, organization_id=seed.organization.id)
    await _own(db_session, seed, link, second.id, teacher_id=other.id)
    await _sync(db_session, seed)

    rows = await _rows(db_session, seed)
    assert list(rows) == [seed.assignment.teacher_id]
    assert rows[seed.assignment.teacher_id][second.id] == (2, 100, False)


async def test_the_planning_view_follows_a_teacher_change_before_the_next_sync(db_session):
    seed = await seed_generatable_school(db_session, module_minutes=100)
    second = await _second_module(db_session, seed)
    link = await _link_id(db_session, seed)
    await _select(db_session, seed, link, second.id)
    await _sync(db_session, seed)
    await _credit(db_session, seed, seed.assignment.id, second.id, 40, "lesson:a")

    other = await create_teacher_profile(db_session, organization_id=seed.organization.id)
    await _own(db_session, seed, link, second.id, teacher_id=other.id)
    planning, executed = await load_planning_requirements(
        db_session, seed.organization.id, [seed.assignment.id]
    )

    assert planning[seed.assignment.id] == (
        ModuleRequirement(seed.module.id, 1, 100),
        ModuleRequirement(second.id, 2, 40),
    )
    assert executed[seed.assignment.id] == {seed.module.id: 0, second.id: 40}
