"""Changing the teacher, hours or order of one module of a class (S9a, F1-W04/W18/W24).

The operation is ``update_class_subject`` with ``modules``. It projects the class
and subject at once, so a past lesson and a credit never change (F1-I04) and the
new owner plans only what is left.
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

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
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularDebt,
    CurricularDebtRevision,
    CurricularExecution,
    CurricularExecutionCredit,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
)
from app.scheduler.infrastructure.operations import (
    class_progress_map,
    record_lesson_log,
    record_operational_lesson_log,
)
from app.scheduler.infrastructure.progress import (
    load_executed_minutes,
    load_open_debt,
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


async def _third_module(db_session, seed, *, minutes: int = HOUR) -> models.Module:
    module = models.Module(
        organization_id=seed.organization.id,
        subject_id=seed.subject.id,
        name="Module 3",
        required_minutes=minutes,
        order=2,
    )
    db_session.add(module)
    await db_session.flush()
    return module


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


async def _lesson_in(db_session, seed, version, module_id: int, *, key: str, hour: int):
    """A past lesson of 60 minutes whose only slice belongs to ``module_id``."""
    start, end = lesson_interval(seed.year.start_date, hour, HOUR)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key=key,
        school_date=seed.year.start_date,
        start=start,
        end=end,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            module_id=module_id,
            offset_minutes=0,
            minutes=HOUR,
        )
    )
    await db_session.flush()
    return lesson


async def _slot_lesson_in(db_session, seed, version, module_id: int, *, key: str):
    """A lesson on the class's first grid slot of the seed date, with one slice."""
    school_date = seed.year.start_date
    slot = await db_session.scalar(
        select(models.Timeslot)
        .where(
            models.Timeslot.organization_id == seed.organization.id,
            models.Timeslot.day_of_week == school_date.weekday(),
        )
        .order_by(models.Timeslot.start_time)
        .limit(1)
    )
    zone = ZoneInfo(seed.year.timezone)
    start = datetime.combine(school_date, slot.start_time, tzinfo=zone).astimezone(UTC)
    end = datetime.combine(school_date, slot.end_time, tzinfo=zone).astimezone(UTC)
    minutes = int((end - start).total_seconds() // 60)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key=key,
        school_date=school_date,
        start=start,
        end=end,
        credit_minutes=minutes,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            module_id=module_id,
            offset_minutes=0,
            minutes=minutes,
        )
    )
    await db_session.flush()
    return lesson, minutes


async def _log_lesson(db_session, seed, lesson, status: str):
    """What the teacher or the direction records once the lesson ended."""
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status=status,
        summary="Registo.",
        notes=None,
        now_utc=lesson.ends_at,
        planning_relevant=True,
    )


async def _decide(db_session, seed, lesson, status: models.LessonOccurrenceStatus):
    """The direction decides the absence of ``lesson``: GAP (furo) or GIVEN (dada)."""
    log = await db_session.scalar(
        select(SchedulerLessonLogV1)
        .where(SchedulerLessonLogV1.lesson_id == lesson.id)
        .execution_options(populate_existing=True)
    )
    await occurrences_v1.update_occurrence(
        db_session,
        seed.organization.id,
        log.id,
        schemas.LessonOccurrenceUpdate(status=status, version=log.revision),
        decided_by_membership_id=seed.membership.id,
        now_utc=lesson.ends_at,
    )


async def _open_debt(db_session, seed) -> dict[int, int]:
    """Open debt minutes of the class per teacher, zero for a teacher without debt."""
    teacher_by_assignment = dict(
        (
            await db_session.execute(
                select(CurricularAssignment.id, CurricularAssignment.teacher_id).where(
                    CurricularAssignment.organization_id == seed.organization.id,
                    CurricularAssignment.class_id == seed.class_.id,
                )
            )
        ).all()
    )
    open_by_claim, claim_assignment = await load_open_debt(
        db_session, seed.organization.id, list(teacher_by_assignment)
    )
    debt = dict.fromkeys(teacher_by_assignment.values(), 0)
    for claim_id, minutes in open_by_claim.items():
        debt[teacher_by_assignment[claim_assignment[claim_id]]] += minutes
    return debt


async def _ledger(db_session, seed) -> list[tuple]:
    """Every execution, credit and debt row: what a change may never rewrite (F1-I04)."""
    executions = await db_session.execute(
        select(
            CurricularExecution.id,
            CurricularExecution.assignment_id,
            CurricularExecution.origin,
            CurricularExecution.revision,
        ).order_by(CurricularExecution.id)
    )
    credits = await db_session.execute(
        select(
            CurricularExecutionCredit.id,
            CurricularExecutionCredit.module_id,
            CurricularExecutionCredit.delta_minutes,
        ).order_by(CurricularExecutionCredit.id)
    )
    debts = await db_session.execute(
        select(
            CurricularDebt.id,
            CurricularDebt.assignment_id,
            CurricularDebt.origin,
            CurricularDebt.origin_revision,
            CurricularDebt.created_minutes,
        ).order_by(CurricularDebt.id)
    )
    revisions = await db_session.execute(
        select(
            CurricularDebtRevision.id,
            CurricularDebtRevision.debt_id,
            CurricularDebtRevision.delta_minutes,
        ).order_by(CurricularDebtRevision.id)
    )
    return [tuple(row) for rows in (executions, credits, debts, revisions) for row in rows.all()]


async def _lessons(db_session, seed) -> list[tuple]:
    rows = await db_session.execute(
        select(
            SchedulerLessonV1.id,
            SchedulerLessonV1.assignment_id,
            SchedulerLessonV1.teacher_id,
            SchedulerLessonV1.credit_minutes,
            SchedulerLessonSliceV1.module_id,
            SchedulerLessonSliceV1.minutes,
        )
        .join(SchedulerLessonSliceV1, SchedulerLessonSliceV1.lesson_id == SchedulerLessonV1.id)
        .order_by(SchedulerLessonV1.id)
    )
    return [tuple(row) for row in rows.all()]


async def test_a_lesson_of_the_old_owner_approved_after_the_move_counts_in_its_module(
    db_session,
):
    """R23: the 60 minutes go to module 2 on the old owner and the new owner has 60 less to plan."""
    seed, second = await _two_module_school(db_session)
    teacher_a = seed.assignment.teacher_id
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson = await _lesson_in(db_session, seed, version, second.id, key="m2", hour=9)
    other = await _teacher(db_session, seed)
    await _change(db_session, seed, {"module_id": second.id, "teacher_id": other.id})

    await _log_lesson(db_session, seed, lesson, "COMPLETED")

    assert await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id]) == {
        seed.assignment.id: {seed.module.id: 0, second.id: HOUR}
    }
    assert (await _rows(db_session, seed))[teacher_a] == {
        seed.module.id: (1, 1500, True),
        second.id: (2, 1500, False),
    }
    other_assignment = await _assignment_id(db_session, seed, other.id)
    planning, _ = await load_planning_requirements(
        db_session, seed.organization.id, [seed.assignment.id, other_assignment]
    )
    assert {
        aid: {row.module_id: row.required_minutes for row in rows} for aid, rows in planning.items()
    } == {
        seed.assignment.id: {seed.module.id: 1500, second.id: HOUR},
        other_assignment: {second.id: 1500 - HOUR},
    }


async def test_a_lesson_approved_after_the_move_goes_to_the_frontier_when_the_module_is_full(
    db_session,
):
    """R23: a module with no minutes left cannot take the late lesson; the old owner's frontier does."""
    seed, second = await _two_module_school(db_session, second=60)
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson = await _lesson_in(db_session, seed, version, second.id, key="m2", hour=9)
    other = await _teacher(db_session, seed)
    await _change(db_session, seed, {"module_id": second.id, "teacher_id": other.id})
    other_assignment = await _assignment_id(db_session, seed, other.id)
    await _credit(db_session, seed, other_assignment, second.id, HOUR, "lesson:b")

    await _log_lesson(db_session, seed, lesson, "COMPLETED")

    assert await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id]) == {
        seed.assignment.id: {seed.module.id: HOUR}
    }


async def test_an_absence_decided_after_the_move_is_a_debt_of_the_new_owner(db_session):
    """R38: the lesson was planned for A, module 2 moved to B, the direction decides furo."""
    seed, second = await _two_module_school(db_session)
    teacher_a = seed.assignment.teacher_id
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson = await _lesson_in(db_session, seed, version, second.id, key="m2", hour=9)
    await _log_lesson(db_session, seed, lesson, "OCCURRENCE")
    other = await _teacher(db_session, seed)
    await _change(db_session, seed, {"module_id": second.id, "teacher_id": other.id})

    await _decide(db_session, seed, lesson, models.LessonOccurrenceStatus.GAP)

    assert await _open_debt(db_session, seed) == {teacher_a: 0, other.id: HOUR}


async def test_the_open_debt_of_a_moved_module_moves_with_it_and_is_never_negative(db_session):
    """W05, R26: 60 minutes of debt follow the module; annulling the module clears them."""
    seed, second = await _two_module_school(db_session)
    teacher_a = seed.assignment.teacher_id
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson = await _lesson_in(db_session, seed, version, second.id, key="m2", hour=9)
    await _log_lesson(db_session, seed, lesson, "OCCURRENCE")
    await _decide(db_session, seed, lesson, models.LessonOccurrenceStatus.GAP)
    assert await _open_debt(db_session, seed) == {teacher_a: HOUR}
    other = await _teacher(db_session, seed)

    await _change(db_session, seed, {"module_id": second.id, "teacher_id": other.id})

    assert await _open_debt(db_session, seed) == {teacher_a: 0, other.id: HOUR}
    origins = (
        await db_session.scalars(
            select(CurricularDebt.origin).where(
                CurricularDebt.organization_id == seed.organization.id
            )
        )
    ).all()
    assert len(origins) == 2 and len(set(origins)) == 1
    dates = (
        await db_session.scalars(
            select(CurricularDebt.origin_date).where(
                CurricularDebt.organization_id == seed.organization.id
            )
        )
    ).all()
    assert dates == [seed.year.start_date] * 2

    link = await _link_id(db_session, seed)
    await class_service.update_class_subject(
        db_session,
        seed.class_.id,
        seed.subject.id,
        schemas.ClassSubjectUpdate(module_ids=[seed.module.id]),
        seed.organization.id,
        seed.membership.id,
    )

    assert link
    assert await _open_debt(db_session, seed) == {teacher_a: 0, other.id: 0}


async def test_a_module_going_back_and_forth_never_collides_a_debt_claim(db_session):
    """R39: furo, move, dada, move back, furo again: one open debt of 60 and no error."""
    seed, second = await _two_module_school(db_session)
    teacher_a = await _qualify_owner(db_session, seed)
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson = await _lesson_in(db_session, seed, version, second.id, key="m2", hour=9)
    await _log_lesson(db_session, seed, lesson, "OCCURRENCE")
    other = await _teacher(db_session, seed)
    await _decide(db_session, seed, lesson, models.LessonOccurrenceStatus.GAP)

    await _change(db_session, seed, {"module_id": second.id, "teacher_id": other.id})
    assert await _open_debt(db_session, seed) == {teacher_a: 0, other.id: HOUR}
    await _decide(db_session, seed, lesson, models.LessonOccurrenceStatus.GIVEN)
    assert await _open_debt(db_session, seed) == {teacher_a: 0, other.id: 0}
    await _change(db_session, seed, {"module_id": second.id, "teacher_id": teacher_a})
    await _decide(db_session, seed, lesson, models.LessonOccurrenceStatus.GAP)

    assert await _open_debt(db_session, seed) == {teacher_a: HOUR, other.id: 0}
    await _change(db_session, seed, {"module_id": second.id, "teacher_id": other.id})
    await _change(db_session, seed, {"module_id": second.id, "teacher_id": teacher_a})
    assert await _open_debt(db_session, seed) == {teacher_a: HOUR, other.id: 0}


async def test_changing_a_module_never_rewrites_a_past_lesson_a_credit_or_a_debt(db_session):
    """F1-I04: the teacher, the hours and the order change; the history only grows."""
    seed, second = await _two_module_school(db_session)
    version = await add_version(db_session, seed, status="ACTIVE")
    given = await _lesson_in(db_session, seed, version, second.id, key="given", hour=9)
    await _log_lesson(db_session, seed, given, "COMPLETED")
    absent = await _lesson_in(db_session, seed, version, second.id, key="absent", hour=11)
    await _log_lesson(db_session, seed, absent, "OCCURRENCE")
    await _decide(db_session, seed, absent, models.LessonOccurrenceStatus.GAP)
    other = await _teacher(db_session, seed)
    lessons = await _lessons(db_session, seed)
    ledger = await _ledger(db_session, seed)

    await _change(
        db_session,
        seed,
        {"module_id": seed.module.id, "order": 1},
        {"module_id": second.id, "order": 0, "required_minutes": 1600},
    )
    await _change(db_session, seed, {"module_id": second.id, "teacher_id": other.id})

    assert await _lessons(db_session, seed) == lessons
    after = await _ledger(db_session, seed)
    assert [row for row in after if row in ledger] == ledger
    assert await _open_debt(db_session, seed) == {seed.assignment.teacher_id: 0, other.id: HOUR}


async def test_a_teacher_of_another_module_of_the_same_subject_can_substitute_with_their_own_module(
    db_session,
):
    """F5-R14: module 3 of the same subject substitutes and credits its own module."""
    seed, _second = await _two_module_school(db_session)
    other = await _teacher(db_session, seed)
    link = await _link_id(db_session, seed)
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson, minutes = await _slot_lesson_in(
        db_session, seed, version, seed.module.id, key="m1"
    )
    third = await _third_module(db_session, seed, minutes=minutes)
    await _select(db_session, seed, link, third.id, teacher_id=other.id)
    await _sync(db_session, seed)
    await _log_lesson(db_session, seed, lesson, "OCCURRENCE")
    log = await db_session.scalar(
        select(SchedulerLessonLogV1).where(SchedulerLessonLogV1.lesson_id == lesson.id)
    )

    diagnostics = await occurrences_v1.get_substitute_diagnostics(
        db_session, seed.organization.id, log.id
    )

    candidate = next(row for row in diagnostics["candidates"] if row["teacher_id"] == other.id)
    assert candidate["eligible"] is True, candidate["exclusions"]

    decided = await occurrences_v1.update_occurrence(
        db_session,
        seed.organization.id,
        log.id,
        schemas.LessonOccurrenceUpdate(
            status=models.LessonOccurrenceStatus.SUBSTITUTED,
            version=log.revision,
            substitute_teacher_id=other.id,
            substitute_subject_id=seed.subject.id,
        ),
        decided_by_membership_id=seed.membership.id,
        now_utc=lesson.ends_at,
    )
    await db_session.commit()
    await record_operational_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        operational_block_id=decided["substitute_block_id"],
        payload=schemas.LessonLogCreate(
            status=models.LessonLogStatus.COMPLETED,
            summary="Módulo do substituto dado.",
            notes=None,
        ),
        now_utc=lesson.ends_at,
    )
    await db_session.commit()

    other_assignment = await _assignment_id(db_session, seed, other.id)
    executed = await load_executed_minutes(db_session, seed.organization.id, [other_assignment])
    assert executed[other_assignment] == {third.id: minutes}
    executed_a = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(executed_a.get(seed.assignment.id, {}).values()) == 0
    open_debt, _ = await load_open_debt(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(open_debt.values()) == minutes


async def test_each_teacher_of_the_modules_of_a_substitute_subject_can_substitute(db_session):
    """A substitute subject shared by two teachers: both are assigned to the class."""
    seed, _second = await _two_module_school(db_session)
    subject = models.Subject(
        name="Inglês", organization_id=seed.organization.id, room_type_id=seed.room.room_type_id
    )
    db_session.add(subject)
    await db_session.flush()
    first = await _teacher(db_session, seed, "Prof. Um", subject_ids=[subject.id])
    last = await _teacher(db_session, seed, "Prof. Dois", subject_ids=[subject.id])
    modules = []
    for order in (0, 1):
        module = models.Module(
            organization_id=seed.organization.id,
            subject_id=subject.id,
            name=f"Inglês {order}",
            required_minutes=1500,
            order=order,
        )
        db_session.add(module)
        modules.append(module)
    link = models.ClassSubjectLink(
        organization_id=seed.organization.id,
        class_id=seed.class_.id,
        subject_id=subject.id,
        grade_level=seed.class_.grade_level,
        teacher_id=first.id,
    )
    db_session.add(link)
    await db_session.flush()
    for module in modules:
        await _select(db_session, seed, link.id, module.id)
    await _sync(db_session, seed)
    await class_service.update_class_subject(
        db_session,
        seed.class_.id,
        subject.id,
        schemas.ClassSubjectUpdate(
            modules=[schemas.ClassModuleValuesUpdate(module_id=modules[1].id, teacher_id=last.id)]
        ),
        seed.organization.id,
        seed.membership.id,
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson = await _lesson_in(db_session, seed, version, seed.module.id, key="m1", hour=9)
    await _log_lesson(db_session, seed, lesson, "OCCURRENCE")
    log = await db_session.scalar(
        select(SchedulerLessonLogV1).where(SchedulerLessonLogV1.lesson_id == lesson.id)
    )

    diagnostics = await occurrences_v1.get_substitute_diagnostics(
        db_session, seed.organization.id, log.id
    )

    assert {
        candidate["teacher_id"]: candidate["exclusions"] for candidate in diagnostics["candidates"]
    } == {first.id: [], last.id: []}
