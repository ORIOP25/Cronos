"""Changing the teacher, hours or order of one module of a class (S9a, F1-W04/W18/W24).

The operation is ``update_class_subject`` with ``modules``. It projects the class
and subject at once, so a past lesson and a credit never change (F1-I04) and the
new owner plans only what is left.
"""

import pytest
from joint_lesson_support import seed_joint_pair
from pydantic import ValidationError
from sqlalchemy import select
from test_module_teachers import (
    CSM,
    _assignment_id,
    _credit,
    _link_id,
    _own,
    _progress,
    _rows,
    _second_module,
    _select,
    _sync,
)

from app import models, schemas
from app.core.exceptions import AppError
from app.scheduler.infrastructure.models import CurricularAssignment
from app.scheduler.infrastructure.operations import class_progress_map
from app.scheduler.infrastructure.progress import (
    load_executed_minutes,
    load_planning_requirements,
)
from app.services import class_service
from tests._support.db_fixtures import create_teacher_profile
from tests._support.scheduler_v1 import (
    add_lesson,
    add_version,
    lesson_interval,
    seed_generatable_school,
)

pytestmark = pytest.mark.postgresql

HOUR = 60


async def _change(db_session, seed, *modules, class_id: int | None = None, **link_fields):
    """Run the operation the class subject screen calls."""
    if modules:
        link_fields["modules"] = list(modules)
    payload = schemas.ClassSubjectUpdate(**link_fields)
    return await class_service.update_class_subject(
        db_session,
        class_id or seed.class_.id,
        seed.subject.id,
        payload,
        seed.organization.id,
        seed.membership.id,
    )


async def _two_module_school(db_session, *, first: int = 1500, second: int = 1500):
    """Module 1 and module 2 of one class, both taught by the seed teacher."""
    seed = await seed_generatable_school(db_session, module_minutes=first)
    module_two = await _second_module(db_session, seed, minutes=second)
    link = await _link_id(db_session, seed)
    await _select(db_session, seed, link, module_two.id)
    await _sync(db_session, seed)
    return seed, module_two


async def _qualify_owner(db_session, seed) -> int:
    """The seed teacher teaches the subject, so the module can come back to them."""
    await db_session.execute(
        models.teacher_subject_link.insert().values(
            organization_id=seed.organization.id,
            teacher_id=seed.assignment.teacher_id,
            subject_id=seed.subject.id,
        )
    )
    return seed.assignment.teacher_id


async def _teacher(db_session, seed, name: str = "Prof. Novo", subject_ids=None):
    return await create_teacher_profile(
        db_session,
        organization_id=seed.organization.id,
        name=name,
        subject_ids=[seed.subject.id] if subject_ids is None else subject_ids,
    )


async def _past_lesson(db_session, seed, minutes: int = 600):
    """A past lesson of the seed teacher: its teacher is recorded on the lesson."""
    version = await add_version(db_session, seed, status="ACTIVE")
    start, end = lesson_interval(seed.year.start_date, 9, minutes)
    return await add_lesson(
        db_session,
        seed,
        version,
        stable_key="past",
        school_date=seed.year.start_date,
        start=start,
        end=end,
    )


async def _planning_total(db_session, seed, module_id: int) -> int:
    """F1-I02: the minutes of one module over every assignment of the class."""
    ids = list(
        await db_session.scalars(
            select(CurricularAssignment.id).where(
                CurricularAssignment.organization_id == seed.organization.id,
                CurricularAssignment.class_id == seed.class_.id,
            )
        )
    )
    planning, _ = await load_planning_requirements(db_session, seed.organization.id, ids)
    return sum(
        row.required_minutes
        for rows in planning.values()
        for row in rows
        if row.module_id == module_id
    )


async def test_a_module_moves_to_a_new_teacher_who_plans_what_is_left(db_session):
    """R03: 25 h module, 10 h given by A, moves to B."""
    seed, second = await _two_module_school(db_session)
    teacher_a = seed.assignment.teacher_id
    await _credit(db_session, seed, seed.assignment.id, second.id, 10 * HOUR, "lesson:a")
    lesson = await _past_lesson(db_session, seed, 10 * HOUR)
    other = await _teacher(db_session, seed)

    await _change(db_session, seed, {"module_id": second.id, "teacher_id": other.id})

    assert await _rows(db_session, seed) == {
        teacher_a: {seed.module.id: (1, 1500, True), second.id: (2, 1500, False)},
        other.id: {second.id: (2, 15 * HOUR, True)},
    }
    assert await _planning_total(db_session, seed, second.id) == 25 * HOUR
    await db_session.refresh(lesson)
    assert (lesson.teacher_id, lesson.assignment_id) == (teacher_a, seed.assignment.id)
    assert await _progress(db_session, seed) == {seed.class_.id: (10.0, 50.0)}
    assert (await class_progress_map(db_session, seed.organization.id, seed.class_.id))[
        second.id
    ] == (10 * HOUR, 0)


async def test_a_module_moved_and_moved_back_keeps_the_hours_and_credits_once(db_session):
    """R04: A to B to A gives the start hours given and left, and no second credit."""
    seed, second = await _two_module_school(db_session)
    teacher_a = await _qualify_owner(db_session, seed)
    await _credit(db_session, seed, seed.assignment.id, second.id, 10 * HOUR, "lesson:a")
    start = await _rows(db_session, seed)
    other = await _teacher(db_session, seed)

    await _change(db_session, seed, {"module_id": second.id, "teacher_id": other.id})
    await _change(db_session, seed, {"module_id": second.id, "teacher_id": teacher_a})

    assert await _rows(db_session, seed) == start
    given = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert given[seed.assignment.id] == {seed.module.id: 0, second.id: 10 * HOUR}
    assert await _planning_total(db_session, seed, second.id) == 25 * HOUR
    assert await _progress(db_session, seed) == {seed.class_.id: (10.0, 50.0)}


async def test_a_finished_module_moves_without_a_requirement_for_the_new_teacher(db_session):
    """R35: M1 all given by A moves to B; B plans nothing of it and nothing fails."""
    seed, second = await _two_module_school(db_session, first=100, second=100)
    teacher_a = seed.assignment.teacher_id
    await _credit(db_session, seed, seed.assignment.id, seed.module.id, 100, "lesson:a")
    other = await _teacher(db_session, seed)

    await _change(db_session, seed, {"module_id": seed.module.id, "teacher_id": other.id})

    assert await _rows(db_session, seed) == {
        teacher_a: {seed.module.id: (1, 100, False), second.id: (2, 100, True)}
    }
    assert (await class_progress_map(db_session, seed.organization.id, seed.class_.id))[
        seed.module.id
    ] == (100, 0)


async def test_the_modules_of_a_class_add_up_to_the_hours_of_the_module(db_session):
    """F1-I02: after a split, the assignments add up to the hours of the module in the class."""
    seed, second = await _two_module_school(db_session)
    await _credit(db_session, seed, seed.assignment.id, second.id, 10 * HOUR, "lesson:a")
    other = await _teacher(db_session, seed)

    await _change(
        db_session,
        seed,
        {"module_id": second.id, "teacher_id": other.id, "required_minutes": 30 * HOUR},
    )

    assert await _planning_total(db_session, seed, second.id) == 30 * HOUR
    assert await _planning_total(db_session, seed, seed.module.id) == 25 * HOUR


async def test_all_modules_moving_to_a_teacher_without_any_move_the_assignment(db_session):
    """W04: the common case changes the teacher of the assignment itself and keeps its history."""
    seed, second = await _two_module_school(db_session)
    await _credit(db_session, seed, seed.assignment.id, second.id, 10 * HOUR, "lesson:a")
    other = await _teacher(db_session, seed)

    await _change(
        db_session,
        seed,
        {"module_id": seed.module.id, "teacher_id": other.id},
        {"module_id": second.id, "teacher_id": other.id},
    )

    assert await _assignment_id(db_session, seed, other.id) == seed.assignment.id
    assert list(await _rows(db_session, seed)) == [other.id]


async def test_hours_below_the_hours_given_are_refused_with_both_values(db_session):
    """F1-I05: the refusal names the hours given and the new hours."""
    seed, second = await _two_module_school(db_session)
    await _credit(db_session, seed, seed.assignment.id, second.id, 10 * HOUR, "lesson:a")

    with pytest.raises(AppError) as refused:
        await _change(db_session, seed, {"module_id": second.id, "required_minutes": 9 * HOUR})

    assert (refused.value.code, refused.value.public_context) == (
        "module_hours_below_given",
        {"module_id": second.id, "given_minutes": 600, "required_minutes": 540},
    )
    assert "600" in refused.value.detail
    assert "540" in refused.value.detail
    assert (await _rows(db_session, seed))[seed.assignment.teacher_id][second.id][1] == 1500


async def test_hours_equal_to_the_hours_given_are_accepted(db_session):
    seed, second = await _two_module_school(db_session)
    await _credit(db_session, seed, seed.assignment.id, second.id, 10 * HOUR, "lesson:a")

    await _change(db_session, seed, {"module_id": second.id, "required_minutes": 10 * HOUR})

    assert (await _rows(db_session, seed))[seed.assignment.teacher_id][second.id] == (
        2,
        10 * HOUR,
        True,
    )


async def test_hours_given_by_another_teacher_count_for_the_minimum(db_session):
    """The hours given are the class total of the module, over every assignment."""
    seed, second = await _two_module_school(db_session)
    await _credit(db_session, seed, seed.assignment.id, second.id, 10 * HOUR, "lesson:a")
    other = await _teacher(db_session, seed)
    await _change(db_session, seed, {"module_id": second.id, "teacher_id": other.id})
    await _credit(
        db_session,
        seed,
        await _assignment_id(db_session, seed, other.id),
        second.id,
        5 * HOUR,
        "lesson:b",
    )

    with pytest.raises(AppError) as refused:
        await _change(db_session, seed, {"module_id": second.id, "required_minutes": 14 * HOUR})

    assert refused.value.public_context["given_minutes"] == 15 * HOUR


async def test_the_order_of_a_class_is_all_or_none_and_unique(db_session):
    """W18: an own order goes on every selected module of the subject, or on none."""
    seed, second = await _two_module_school(db_session, first=100, second=100)

    for modules in (
        ({"module_id": second.id, "order": 0},),
        ({"module_id": seed.module.id, "order": 3}, {"module_id": second.id, "order": 3}),
    ):
        with pytest.raises(AppError) as refused:
            await _change(db_session, seed, *modules)
        assert refused.value.code == "module_order_invalid"

    await _change(
        db_session,
        seed,
        {"module_id": seed.module.id, "order": 1},
        {"module_id": second.id, "order": 0},
    )
    assert (await _rows(db_session, seed))[seed.assignment.teacher_id] == {
        seed.module.id: (2, 100, True),
        second.id: (1, 100, True),
    }

    await _change(
        db_session,
        seed,
        {"module_id": seed.module.id, "order": None},
        {"module_id": second.id, "order": None},
    )
    assert (await _rows(db_session, seed))[seed.assignment.teacher_id] == {
        seed.module.id: (1, 100, True),
        second.id: (2, 100, True),
    }


async def test_a_negative_order_or_zero_hours_never_reach_the_service():
    for values in ({"order": -1}, {"required_minutes": 0}):
        with pytest.raises(ValidationError):
            schemas.ClassSubjectUpdate(modules=[{"module_id": 1, **values}])


async def test_saving_the_module_selection_keeps_the_own_values_of_the_class(db_session):
    seed, second = await _two_module_school(db_session, first=100, second=100)
    other = await _teacher(db_session, seed)
    await _change(
        db_session,
        seed,
        {"module_id": second.id, "teacher_id": other.id, "required_minutes": 80, "order": 5},
        {"module_id": seed.module.id, "order": 6},
    )

    await _change(db_session, seed, module_ids=[seed.module.id, second.id])

    own = await db_session.execute(
        select(CSM.c.module_id, CSM.c.teacher_id, CSM.c.required_minutes, CSM.c.order).where(
            CSM.c.class_subject_link_id == await _link_id(db_session, seed)
        )
    )
    assert sorted(own.all()) == sorted(
        [(second.id, other.id, 80, 5), (seed.module.id, None, None, 6)]
    )


async def test_the_new_module_owner_must_be_a_qualified_active_teacher_of_the_school(db_session):
    seed, second = await _two_module_school(db_session)
    unqualified = await _teacher(db_session, seed, "Prof. Sem", subject_ids=[])
    inactive = await _teacher(db_session, seed, "Prof. Inativo")
    membership = await db_session.get(
        models.OrganizationMembership, inactive.organization_membership_id
    )
    membership.lifecycle_status = models.MembershipLifecycleStatus.archived
    await db_session.flush()

    codes = []
    for teacher_id in (unqualified.id, inactive.id, 10**9):
        with pytest.raises(AppError) as refused:
            await _change(db_session, seed, {"module_id": second.id, "teacher_id": teacher_id})
        codes.append(refused.value.code)

    assert codes == ["teacher_competency_missing", "teacher_inactive", "resource_not_found"]
    assert list(await _rows(db_session, seed)) == [seed.assignment.teacher_id]


async def test_a_module_that_is_not_selected_in_the_class_is_refused(db_session):
    seed, _ = await _two_module_school(db_session)
    third = await _second_module(db_session, seed, order=2)

    with pytest.raises(AppError) as refused:
        await _change(db_session, seed, {"module_id": third.id, "required_minutes": 60})

    assert refused.value.code == "bad_request"


async def test_an_inactive_current_owner_can_still_have_the_hours_edited(db_session):
    """W02: the check applies to a teacher being set, not to the one who already owns it."""
    seed, second = await _two_module_school(db_session)
    owner = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    membership = await db_session.get(
        models.OrganizationMembership, owner.organization_membership_id
    )
    membership.lifecycle_status = models.MembershipLifecycleStatus.archived
    await db_session.flush()

    await _change(db_session, seed, {"module_id": second.id, "required_minutes": 20 * HOUR})

    assert (await _rows(db_session, seed))[owner.id][second.id][1] == 20 * HOUR


async def test_the_change_bumps_the_revisions_a_running_generation_checks(db_session):
    """A generation that started before the change sees different input and planning revisions."""
    seed, second = await _two_module_school(db_session)
    other = await _teacher(db_session, seed)
    state = await db_session.get(models.SchedulerSchoolYearState, seed.state.id)
    before = (state.input_revision, state.planning_revision)

    await _change(db_session, seed, {"module_id": second.id, "teacher_id": other.id})
    await db_session.refresh(state)

    assert (state.input_revision, state.planning_revision) == (before[0] + 1, before[1] + 1)


async def test_without_a_school_year_the_change_saves_and_projects_nothing(db_session):
    seed, second = await _two_module_school(db_session)
    other = await _teacher(db_session, seed)
    seed.year.is_active = False
    await db_session.flush()

    await _change(db_session, seed, {"module_id": second.id, "teacher_id": other.id})

    assert list(await _rows(db_session, seed)) == [seed.assignment.teacher_id]
    own = await db_session.scalar(
        select(CSM.c.teacher_id).where(
            CSM.c.class_subject_link_id == await _link_id(db_session, seed),
            CSM.c.module_id == second.id,
        )
    )
    assert own == other.id


async def test_the_projection_touches_only_the_class_and_subject_that_changed(db_session):
    """W24: another class keeps its rows even when its plan would project differently."""
    seed, second = await _two_module_school(db_session)
    other_class = models.Class(
        name="B",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=seed.course.id,
        organization_id=seed.organization.id,
    )
    db_session.add(other_class)
    await db_session.flush()
    other_link = models.ClassSubjectLink(
        organization_id=seed.organization.id,
        class_id=other_class.id,
        subject_id=seed.subject.id,
        grade_level=10,
        teacher_id=seed.assignment.teacher_id,
    )
    db_session.add(other_link)
    await db_session.flush()
    await _select(db_session, seed, other_link.id, seed.module.id)
    teacher = await _teacher(db_session, seed)

    await _change(db_session, seed, {"module_id": second.id, "teacher_id": teacher.id})

    assert await _rows(db_session, seed, other_class.id) == {}


async def test_a_joint_module_has_the_same_teacher_and_hours_in_every_class(db_session):
    """W01: editing one class of a joint module edits all of them."""
    seed, class_b, _, group = await seed_joint_pair(db_session, module_minutes=1500)
    await _sync(db_session, seed)
    other = await _teacher(db_session, seed)

    await _change(
        db_session,
        seed,
        {"module_id": seed.module.id, "teacher_id": other.id, "required_minutes": 1800},
    )

    values = await db_session.execute(
        select(CSM.c.class_subject_link_id, CSM.c.teacher_id, CSM.c.required_minutes).where(
            CSM.c.module_id == seed.module.id
        )
    )
    assert sorted((teacher, minutes) for _, teacher, minutes in values.all()) == [
        (other.id, 1800),
        (other.id, 1800),
    ]
    assert await _rows(db_session, seed, class_b.id) == {
        other.id: {seed.module.id: (1, 1800, True)}
    }


async def test_a_joint_link_teacher_change_is_refused_when_a_member_differs(db_session):
    """W01: a class that holds other hours for the joint module blocks the change."""
    seed, class_b, _, _ = await seed_joint_pair(db_session, module_minutes=1500)
    link_b = await _link_id(db_session, seed, class_b.id)
    await _own(db_session, seed, link_b, seed.module.id, required_minutes=1800)
    other = await _teacher(db_session, seed)

    with pytest.raises(AppError) as refused:
        await _change(db_session, seed, teacher_id=other.id)

    assert (refused.value.kind, refused.value.code) == ("conflict", "joint_module_values_differ")
    link_a = await db_session.get(models.ClassSubjectLink, await _link_id(db_session, seed))
    assert link_a.teacher_id == seed.assignment.teacher_id


async def test_a_teacher_owning_only_a_module_counts_as_assigned_to_the_class(db_session):
    """The count of classes of an eligible teacher follows the owner of each module."""
    seed, second = await _two_module_school(db_session)
    teacher_a = await _qualify_owner(db_session, seed)
    other = await _teacher(db_session, seed)
    await _change(db_session, seed, {"module_id": second.id, "teacher_id": other.id})

    teachers = await class_service.get_eligible_teachers_for_subject(
        db_session, seed.subject.id, seed.organization.id
    )

    counts = {item["id"]: item["current_classes_count"] for item in teachers}
    assert counts[other.id] == 1
    assert counts[teacher_a] == 1
    assert {item["id"]: item["is_assigned_elsewhere"] for item in teachers}[other.id] is True
