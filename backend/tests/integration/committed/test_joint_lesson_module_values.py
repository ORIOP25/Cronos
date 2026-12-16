"""The candidates of a joint lesson list the teacher and hours of each module (S11, W01).

A joint module has one teacher and one set of hours in every class, so the screen needs
the value each candidate class holds for each of its selected modules.
"""

import pytest
from joint_lesson_support import seed_joint_pair
from test_module_teachers import _link_id, _own

from app.services import joint_lesson_service
from tests._support.db_fixtures import create_teacher_profile

pytestmark = pytest.mark.postgresql


async def _candidate_b(db_session, seed, group, class_b):
    candidates = await joint_lesson_service.get_joint_candidates(
        db_session,
        seed.subject.id,
        seed.class_.id,
        seed.organization.id,
        group_id=group.id,
    )
    return next(item for item in candidates if item.class_id == class_b.id)


async def test_a_candidate_without_own_values_lists_the_inherited_teacher_and_hours(db_session):
    seed, class_b, _, group = await seed_joint_pair(db_session, module_minutes=6000)

    candidate = await _candidate_b(db_session, seed, group, class_b)

    assert [item.model_dump() for item in candidate.modules] == [
        {
            "module_id": seed.module.id,
            "teacher_id": seed.assignment.teacher_id,
            "own_teacher_id": None,
            "required_minutes": 6000,
        }
    ]


async def test_a_candidate_lists_the_own_teacher_and_hours_of_its_module(db_session):
    seed, class_b, _, group = await seed_joint_pair(db_session, module_minutes=6000)
    other = await create_teacher_profile(
        db_session,
        organization_id=seed.organization.id,
        name="Prof. Outro",
        subject_ids=[seed.subject.id],
    )
    link_b = await _link_id(db_session, seed, class_b.id)
    await _own(db_session, seed, link_b, seed.module.id, teacher_id=other.id, required_minutes=7200)
    await db_session.commit()

    candidate = await _candidate_b(db_session, seed, group, class_b)

    assert [item.model_dump() for item in candidate.modules] == [
        {
            "module_id": seed.module.id,
            "teacher_id": other.id,
            "own_teacher_id": other.id,
            "required_minutes": 7200,
        }
    ]
    assert candidate.teacher_id == seed.assignment.teacher_id
