"""The engine plans each module with its own teacher, hours and order (S10a, F1-W01).

One class subject can have several teachers, each with its own assignment. A joint
group splits by teacher: every teacher plans a joint unit over the modules they
teach to the member classes. Module order binds only the modules of one teacher.
"""

import pytest
from sqlalchemy import select
from test_module_teacher_change import (
    _log_lesson,
    _qualify_owner,
    _slot_lesson_in,
    _teacher,
    _two_module_school,
)
from test_module_teachers import (
    _assignment_id,
    _credit,
    _link_id,
    _own,
    _second_module,
    _select,
    _sync,
)

from app import models, schemas
from app.core.exceptions import AppError
from app.scheduler.composition import generate_schedule
from app.scheduler.domain.candidate import SchedulingStrategy
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularRequirement,
    SchedulerLessonLogV1,
)
from app.scheduler.infrastructure.operations import record_operational_lesson_log
from app.scheduler.infrastructure.progress import load_executed_minutes, load_open_debt
from app.scheduler.infrastructure.snapshot import load_snapshot
from app.services import joint_lesson_service
from tests._support.scheduler_v1 import (
    MOMENT,
    add_class_sharing_subject,
    add_version,
    seed_generatable_school,
    seed_joint_school,
)

pytestmark = pytest.mark.postgresql

HOUR = 60


async def _generate(db_session, seed):
    """The snapshot of a first generation and the engine result for it."""
    await db_session.commit()
    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )
    return bundle, generate_schedule(bundle.snapshot, bundle.periods, time_limit_seconds=5)


def _spans(result, module_id: int):
    """Start and end of every lesson slice of one module, in time order."""
    return sorted(
        (lesson.period.start_utc, lesson.period.end_utc)
        for lesson in result.candidate.lessons
        for piece in lesson.slices
        if piece.module_id == module_id
    )


def _unit_teachers(bundle) -> dict[str, int]:
    """The teacher of every planning unit, by unit key."""
    teacher_by_unit = {row.assignment_id: row.teacher_id for row in bundle.snapshot.assignments}
    return {key: teacher_by_unit[unit_id] for key, unit_id in bundle.unit_keys.items()}


def _planned_minutes(bundle, result, class_id: int, module_id: int) -> int:
    """What the plan still gives one class of a module: its slices in the lessons it attends."""
    classes = {row.assignment_id: row.class_ids for row in bundle.snapshot.assignments}
    return sum(
        piece.credit_minutes
        for lesson in result.candidate.lessons
        if class_id in classes[lesson.assignment_id]
        for piece in lesson.slices
        if piece.module_id == module_id
    )


async def _third_module(db_session, seed, *, minutes: int) -> models.Module:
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


async def test_each_teacher_of_a_class_plans_their_modules_and_order_binds_one_teacher(
    db_session,
):
    """R01: M1 and M2 by A, M3 by B: two assignments, M1 before M2, M3 free of both."""
    seed = await seed_generatable_school(db_session, module_minutes=100)
    second = await _second_module(db_session, seed, minutes=100)
    third = await _third_module(db_session, seed, minutes=100)
    teacher_b = await _teacher(db_session, seed, "Prof. B")
    link = await _link_id(db_session, seed)
    await _select(db_session, seed, link, second.id)
    await _select(db_session, seed, link, third.id, teacher_id=teacher_b.id)
    await _sync(db_session, seed)
    teacher_a = seed.assignment.teacher_id

    bundle, result = await _generate(db_session, seed)

    assert _unit_teachers(bundle) == {
        f"A:{await _assignment_id(db_session, seed, teacher_a)}": teacher_a,
        f"A:{await _assignment_id(db_session, seed, teacher_b.id)}": teacher_b.id,
    }
    assert bundle.snapshot.precedences == ()
    assert result.outcome == "COMPLETE"
    assert _spans(result, seed.module.id)[-1][1] <= _spans(result, second.id)[0][0]
    assert len(_spans(result, third.id)) == 2


async def test_a_teacher_of_another_module_of_the_same_subject_substitutes_with_their_own_module(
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


async def test_a_joint_group_with_one_teacher_per_module_plans_one_joint_unit_each(db_session):
    """R25: M1 joint with A, M2 joint with B in the same two classes: two units in parallel."""
    joint = await seed_joint_school(db_session, module_minutes=100)
    base = joint.base
    second = await _second_module(db_session, base, minutes=100)
    teacher_b = await _teacher(db_session, base, "Prof. B")
    for link in joint.link_ids:
        await _select(db_session, base, link, second.id, teacher_id=teacher_b.id)
    await db_session.execute(
        models.joint_lesson_group_module.insert().values(
            organization_id=base.organization.id, group_id=joint.group_id, module_id=second.id
        )
    )
    await _sync(db_session, base)

    bundle, result = await _generate(db_session, base)

    first_key = f"J:{joint.group_id}:{base.module.id}"
    second_key = f"J:{joint.group_id}:{second.id}"
    assert _unit_teachers(bundle) == {
        first_key: base.assignment.teacher_id,
        second_key: teacher_b.id,
    }
    classes = {row.assignment_id: row.class_ids for row in bundle.snapshot.assignments}
    assert {classes[unit_id] for unit_id in bundle.unit_keys.values()} == {
        (base.class_.id, joint.second_class.id)
    }
    assert bundle.snapshot.precedences == ()
    assert result.outcome == "COMPLETE"


async def test_a_joint_module_moved_to_one_teacher_ends_every_class_with_the_full_hours(
    db_session,
):
    """R33: 25 h joint module 2, 10 h and 8 h given by A, moves to B in both classes."""
    joint = await seed_joint_school(db_session, module_minutes=100)
    base = joint.base
    second = await _second_module(db_session, base, minutes=25 * HOUR)
    given = {base.class_.id: 10 * HOUR, joint.second_class.id: 8 * HOUR}
    teacher_b = await _teacher(db_session, base, "Prof. B")
    for link in joint.link_ids:
        await _select(db_session, base, link, second.id)
    await db_session.execute(
        models.joint_lesson_group_module.insert().values(
            organization_id=base.organization.id, group_id=joint.group_id, module_id=second.id
        )
    )
    await _sync(db_session, base)
    for assignment_id, class_id in zip(
        joint.assignment_ids, (base.class_.id, joint.second_class.id), strict=True
    ):
        await _credit(
            db_session, base, assignment_id, second.id, given[class_id], f"lesson:{class_id}"
        )
    for link in joint.link_ids:
        await _own(db_session, base, link, second.id, teacher_id=teacher_b.id)
    await _sync(db_session, base)

    bundle, result = await _generate(db_session, base)

    teachers = _unit_teachers(bundle)
    assert teachers[f"J:{joint.group_id}:{second.id}"] == teacher_b.id
    assert teachers[f"J:{joint.group_id}:{base.module.id}"] == base.assignment.teacher_id
    assert result.outcome == "COMPLETE"
    for class_id, minutes in given.items():
        assert minutes + _planned_minutes(bundle, result, class_id, second.id) == 25 * HOUR


def _joint_write(seed, other_class, *module_ids, teacher_id: int):
    return schemas.JointLessonGroupWrite(
        subject_id=seed.subject.id,
        class_ids=[seed.class_.id, other_class.id],
        module_ids=list(module_ids),
        teacher_id=teacher_id,
    )


async def test_a_joint_group_needs_the_same_teacher_for_a_module_in_every_class(db_session):
    """W01: forming a group over classes whose joint module has two teachers is refused."""
    seed = await seed_generatable_school(db_session, module_minutes=100)
    other_class, _assignment, other_link = await add_class_sharing_subject(
        db_session, seed, name="B", module_minutes=100
    )
    teacher_a = await _qualify_owner(db_session, seed)
    teacher_b = await _teacher(db_session, seed, "Prof. B")
    await _own(db_session, seed, other_link.id, seed.module.id, teacher_id=teacher_b.id)

    with pytest.raises(AppError) as refused:
        await joint_lesson_service.create_joint_group(
            db_session,
            _joint_write(seed, other_class, seed.module.id, teacher_id=teacher_a),
            seed.organization.id,
            seed.membership.id,
        )

    assert (refused.value.kind, refused.value.code) == ("conflict", "joint_module_values_differ")


async def test_a_joint_group_accepts_one_teacher_per_module(db_session):
    """W01: module 1 with A and module 2 with B in both classes forms one group."""
    seed = await seed_generatable_school(db_session, module_minutes=100)
    second = await _second_module(db_session, seed, minutes=100)
    other_class, _assignment, other_link = await add_class_sharing_subject(
        db_session, seed, name="B", module_minutes=100
    )
    teacher_a = await _qualify_owner(db_session, seed)
    teacher_b = await _teacher(db_session, seed, "Prof. B")
    for link in (await _link_id(db_session, seed), other_link.id):
        await _select(db_session, seed, link, second.id, teacher_id=teacher_b.id)

    group_id = await joint_lesson_service.create_joint_group(
        db_session,
        _joint_write(seed, other_class, seed.module.id, second.id, teacher_id=teacher_a),
        seed.organization.id,
        seed.membership.id,
    )

    assert group_id > 0


async def _plain_subject(db_session, joint, name: str, *module_minutes: int) -> list[int]:
    """A subject with its own teacher, taken by both classes with the catalogue values."""
    base = joint.base
    subject = models.Subject(
        name=name,
        organization_id=base.organization.id,
        room_type_id=base.subject.room_type_id,
    )
    db_session.add(subject)
    await db_session.flush()
    teacher = await _teacher(db_session, base, f"Prof. {name}", subject_ids=[subject.id])
    modules = [
        models.Module(
            organization_id=base.organization.id,
            subject_id=subject.id,
            name=f"{name} {order + 1}",
            required_minutes=minutes,
            order=order,
        )
        for order, minutes in enumerate(module_minutes)
    ]
    db_session.add_all(modules)
    await db_session.flush()
    assignment_ids = []
    for class_ in (base.class_, joint.second_class):
        assignment = CurricularAssignment(
            organization_id=base.organization.id,
            school_year_id=base.year.id,
            class_id=class_.id,
            subject_id=subject.id,
            teacher_id=teacher.id,
        )
        link = models.ClassSubjectLink(
            organization_id=base.organization.id,
            class_id=class_.id,
            subject_id=subject.id,
            grade_level=class_.grade_level,
            teacher_id=teacher.id,
        )
        db_session.add_all((assignment, link))
        await db_session.flush()
        for sequence, module in enumerate(modules, start=1):
            db_session.add(
                CurricularRequirement(
                    organization_id=base.organization.id,
                    assignment_id=assignment.id,
                    module_id=module.id,
                    sequence=sequence,
                    required_minutes=module.required_minutes,
                )
            )
            await _select(db_session, base, link.id, module.id)
        assignment_ids.append(assignment.id)
    await db_session.flush()
    return assignment_ids


# The snapshot of the school below with no module values. It equals the digest recorded
# on main 7df5164b (15fdcf7d...) once the empty authorized_after_preferred_class_ids
# field added later on main is removed; the snapshot carries no module values.
SCHOOL_WITHOUT_MODULE_VALUES_DIGEST = (
    "ec297578f72acf63f6778ca2a587ae186c70a7861528de406ebea9cf7b126e75"
)


async def test_a_school_with_no_module_values_keeps_its_snapshot_and_unit_keys(db_session):
    """R17: nothing set per module, so the snapshot and its unit keys stay without module values."""
    joint = await seed_joint_school(db_session, module_minutes=100)
    first = await _plain_subject(db_session, joint, "Alpha", 150, 90)
    second = await _plain_subject(db_session, joint, "Beta", 120)
    await db_session.commit()

    bundle = await load_snapshot(
        db_session,
        joint.base.organization.id,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        now_utc=MOMENT,
        school_year_id=joint.base.year.id,
    )

    expected_keys = {f"J:{joint.group_id}:{joint.base.module.id}"} | {
        f"A:{assignment_id}" for assignment_id in (*first, *second)
    }
    assert set(bundle.unit_keys) == expected_keys
    assert bundle.digest == SCHOOL_WITHOUT_MODULE_VALUES_DIGEST
