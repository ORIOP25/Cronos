"""What the class subject screen reads for each module of a class (S11).

A module shows the teacher, hours and order that apply to the class, and the own
values that the class set, or ``None`` when the module inherits.
"""

import pytest
from sqlalchemy import event
from test_module_teachers import _link_id, _own, _second_module, _select

from app import models
from app.services import class_service
from tests._support.db_fixtures import create_teacher_profile
from tests._support.scheduler_v1 import seed_generatable_school

pytestmark = pytest.mark.postgresql

HOUR = 60


async def _school(db_session):
    """Two selected modules of one subject: 25 h and 10 h, taught by the link teacher."""
    seed = await seed_generatable_school(db_session, module_minutes=25 * HOUR)
    second = await _second_module(db_session, seed, minutes=10 * HOUR)
    link_id = await _link_id(db_session, seed)
    await _select(db_session, seed, link_id, second.id)
    return seed, second, link_id


async def _modules(db_session, seed) -> dict[int, dict]:
    listing = await class_service.get_class_subjects(
        db_session, seed.class_.id, seed.organization.id
    )
    return {module["id"]: module for module in listing["subjects"][0]["modules"]}


async def _other_teacher(db_session, seed, name="Prof. Outro"):
    return await create_teacher_profile(
        db_session,
        organization_id=seed.organization.id,
        name=name,
        subject_ids=[seed.subject.id],
    )


async def test_a_module_without_own_values_shows_the_inherited_ones(db_session):
    seed, second, link_id = await _school(db_session)
    link = await db_session.get(models.ClassSubjectLink, link_id)

    modules = await _modules(db_session, seed)

    for module_id, hours in ((seed.module.id, 25), (second.id, 10)):
        module = modules[module_id]
        assert module["teacher_id"] == link.teacher_id
        assert module["teacher_name"] is not None
        assert module["teacher_is_active"] is True
        assert module["hours_total"] == hours
        assert (module["own_teacher_id"], module["own_required_minutes"], module["own_order"]) == (
            None,
            None,
            None,
        )


async def test_a_module_with_own_values_shows_them_and_the_ones_it_would_inherit(db_session):
    seed, second, link_id = await _school(db_session)
    other = await _other_teacher(db_session, seed)
    await _own(
        db_session, seed, link_id, second.id,
        teacher_id=other.id, required_minutes=12 * HOUR, order=7,
    )  # fmt: skip

    modules = await _modules(db_session, seed)

    module = modules[second.id]
    assert (module["teacher_id"], module["teacher_name"]) == (other.id, "Prof. Outro")
    assert (module["hours_total"], module["order"]) == (12, 7)
    assert (module["own_teacher_id"], module["own_required_minutes"], module["own_order"]) == (
        other.id,
        12 * HOUR,
        7,
    )
    assert (module["catalogue_hours_total"], module["catalogue_order"]) == (10, 1)
    untouched = modules[seed.module.id]
    assert untouched["own_teacher_id"] is None
    assert untouched["teacher_id"] != other.id


async def test_a_module_of_an_archived_teacher_is_flagged_but_keeps_the_name(db_session):
    seed, second, link_id = await _school(db_session)
    other = await _other_teacher(db_session, seed)
    await _own(db_session, seed, link_id, second.id, teacher_id=other.id)
    membership = await db_session.get(
        models.OrganizationMembership, other.organization_membership_id
    )
    membership.lifecycle_status = models.MembershipLifecycleStatus.archived
    await db_session.flush()

    modules = await _modules(db_session, seed)

    assert modules[second.id]["teacher_is_active"] is False
    assert modules[second.id]["teacher_name"] == "Prof. Outro"
    assert modules[seed.module.id]["teacher_is_active"] is True


async def test_a_module_without_any_teacher_has_no_teacher_and_is_not_flagged(db_session):
    seed, second, link_id = await _school(db_session)
    link = await db_session.get(models.ClassSubjectLink, link_id)
    link.teacher_id = None
    await db_session.flush()

    module = (await _modules(db_session, seed))[second.id]

    assert (module["teacher_id"], module["teacher_name"], module["teacher_is_active"]) == (
        None,
        None,
        None,
    )


async def test_the_class_dashboard_lists_the_hours_teacher_and_order_of_the_class(db_session):
    seed, second, link_id = await _school(db_session)
    other = await _other_teacher(db_session, seed)
    await _own(
        db_session, seed, link_id, second.id,
        teacher_id=other.id, required_minutes=12 * HOUR, order=0,
    )  # fmt: skip
    await _own(db_session, seed, link_id, seed.module.id, order=3)

    details = await class_service.get_class_full_details(
        db_session, seed.class_.id, seed.organization.id
    )

    subject = details["subjects"][0]
    assert [
        (m["id"], m["hours_total"], m["order"], m["teacher_name"]) for m in subject["modules"]
    ] == [
        (second.id, 12, 0, "Prof. Outro"),
        (seed.module.id, 25, 3, subject["modules"][1]["teacher_name"]),
    ]
    assert subject["modules"][1]["teacher_name"] not in (None, "Prof. Outro")
    assert subject["total_hours"] == 37


async def test_the_number_of_statements_does_not_grow_with_the_own_values(db_session):
    seed, second, link_id = await _school(db_session)
    statements: list[str] = []

    def record(_conn, _cursor, statement, _params, _context, _many):
        statements.append(statement)

    async def count() -> int:
        statements.clear()
        engine = db_session.get_bind()
        event.listen(engine, "before_cursor_execute", record)
        try:
            await class_service.get_class_subjects(db_session, seed.class_.id, seed.organization.id)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        return len(statements)

    before = await count()
    other = await _other_teacher(db_session, seed)
    await _own(db_session, seed, link_id, second.id, teacher_id=other.id, required_minutes=60)
    await _own(db_session, seed, link_id, seed.module.id, teacher_id=other.id)

    assert await count() == before
