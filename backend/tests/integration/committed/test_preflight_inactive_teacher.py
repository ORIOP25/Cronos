"""F3-R21: inactive teacher assignments warn in preflight and mark the snapshot."""

import pytest
from sqlalchemy import delete, select

from app import models
from app.scheduler.domain.candidate import SchedulingStrategy
from app.scheduler.infrastructure.snapshot import load_snapshot
from app.services.preflight_service import PreflightService
from tests._support.db_fixtures import create_teacher_profile
from tests._support.scheduler_v1 import MOMENT, seed_generatable_school

pytestmark = pytest.mark.postgresql

CSM = models.class_subject_module


async def _add_module(db_session, seed, name: str, order: int) -> models.Module:
    module = models.Module(
        organization_id=seed.organization.id,
        subject_id=seed.subject.id,
        name=name,
        required_minutes=60,
        order=order,
    )
    db_session.add(module)
    await db_session.flush()
    return module


async def _link_id(db_session, seed) -> int:
    return await db_session.scalar(
        select(models.ClassSubjectLink.id).where(
            models.ClassSubjectLink.organization_id == seed.organization.id,
            models.ClassSubjectLink.class_id == seed.class_.id,
            models.ClassSubjectLink.subject_id == seed.subject.id,
        )
    )


async def _select_module(db_session, seed, link_id: int, module_id: int, teacher_id: int):
    await db_session.execute(
        CSM.insert().values(
            organization_id=seed.organization.id,
            class_subject_link_id=link_id,
            module_id=module_id,
            teacher_id=teacher_id,
        )
    )
    await db_session.flush()


async def _qualify(db_session, seed, teacher_id: int) -> None:
    await db_session.execute(
        models.teacher_subject_link.insert().values(
            organization_id=seed.organization.id,
            teacher_id=teacher_id,
            subject_id=seed.subject.id,
        )
    )
    await db_session.flush()


async def _teacher_membership(db_session, teacher: models.Teacher):
    return await db_session.get(models.OrganizationMembership, teacher.organization_membership_id)


async def test_preflight_warns_for_inactive_teacher_and_blocks_unqualified_active_teacher(
    db_session,
):
    seed = await seed_generatable_school(db_session)
    settings = await db_session.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == seed.organization.id
        )
    )
    if settings is None:
        settings = models.OrganizationSettings(organization_id=seed.organization.id)
        db_session.add(settings)
    settings.school_start_date = seed.year.start_date
    settings.school_hard_end_date = seed.year.hard_end_date
    await db_session.flush()
    await _qualify(db_session, seed, seed.assignment.teacher_id)
    link_id = await _link_id(db_session, seed)
    teacher_b = await create_teacher_profile(
        db_session,
        organization_id=seed.organization.id,
        name="Prof. B",
        subject_ids=[seed.subject.id],
    )
    teacher_c = await create_teacher_profile(
        db_session,
        organization_id=seed.organization.id,
        name="Prof. Inativo",
        subject_ids=[seed.subject.id],
    )
    second = await _add_module(db_session, seed, "Module 2", 1)
    third = await _add_module(db_session, seed, "Module 3", 2)
    await _select_module(db_session, seed, link_id, second.id, teacher_b.id)
    await _select_module(db_session, seed, link_id, third.id, teacher_c.id)
    service = PreflightService(db_session)
    route = f"/courses/{seed.course.id}/classes/{seed.class_.id}/subjects"

    initial = await service.evaluate(
        organization_id=seed.organization.id, school_year_id=seed.year.id
    )
    assert not [i for i in initial.issues if i.code == "INVALID_TEACHER_ASSIGNMENT"]

    membership_c = await _teacher_membership(db_session, teacher_c)
    membership_c.lifecycle_status = models.MembershipLifecycleStatus.archived
    await db_session.flush()

    archived = await service.evaluate(
        organization_id=seed.organization.id, school_year_id=seed.year.id
    )
    archived_issues = [i for i in archived.issues if i.code == "INVALID_TEACHER_ASSIGNMENT"]
    assert archived.status != "BLOCKED", [(i.code, i.severity, i.message) for i in archived.issues]
    assert [(i.severity, i.message) for i in archived_issues] == [
        (
            "WARNING",
            "Atribuição inválida: o professor Prof. Inativo na turma A (Subject), "
            "módulo Module 3, não está ativo ou não pode ensinar.",
        )
    ]
    assert archived_issues[0].route == route

    # An active teacher who does not teach the subject stays a blocker, even when
    # another module only has an inactive teacher.
    await db_session.execute(
        delete(models.teacher_subject_link).where(
            models.teacher_subject_link.c.organization_id == seed.organization.id,
            models.teacher_subject_link.c.teacher_id == teacher_b.id,
            models.teacher_subject_link.c.subject_id == seed.subject.id,
        )
    )
    await db_session.flush()
    mixed = await service.evaluate(
        organization_id=seed.organization.id, school_year_id=seed.year.id
    )
    assert mixed.status == "BLOCKED"
    mixed_issues = [i for i in mixed.issues if i.code == "INVALID_TEACHER_ASSIGNMENT"]
    assert sorted((i.severity, i.message) for i in mixed_issues) == [
        (
            "BLOCKER",
            "Atribuição inválida: o professor Prof. B na turma A (Subject), "
            "módulo Module 2, não tem qualificação na disciplina.",
        ),
        (
            "WARNING",
            "Atribuição inválida: o professor Prof. Inativo na turma A (Subject), "
            "módulo Module 3, não está ativo ou não pode ensinar.",
        ),
    ]
    await _qualify(db_session, seed, teacher_b.id)

    # An active membership without the teaching capability is inactive as well.
    membership_c.lifecycle_status = models.MembershipLifecycleStatus.active
    membership_c.teacher_access_mode = None
    membership_c.can_teach = False
    membership_c.can_admin = True
    await db_session.flush()
    cannot_teach = await service.evaluate(
        organization_id=seed.organization.id, school_year_id=seed.year.id
    )
    cannot_teach_issues = [i for i in cannot_teach.issues if i.code == "INVALID_TEACHER_ASSIGNMENT"]
    assert cannot_teach.status != "BLOCKED"
    assert [(i.severity, i.message) for i in cannot_teach_issues] == [
        (
            "WARNING",
            "Atribuição inválida: o professor Prof. Inativo na turma A (Subject), "
            "módulo Module 3, não está ativo ou não pode ensinar.",
        )
    ]

    # Restored qualification of the active teacher clears the assignment issues.
    membership_c.teacher_access_mode = models.TeacherAccessMode.scheduler_only
    membership_c.can_teach = True
    membership_c.can_admin = False
    await db_session.flush()
    restored = await service.evaluate(
        organization_id=seed.organization.id, school_year_id=seed.year.id
    )
    assert not [i for i in restored.issues if i.code == "INVALID_TEACHER_ASSIGNMENT"]


async def test_snapshot_marks_archived_and_non_teaching_teachers_as_inactive(db_session):
    seed = await seed_generatable_school(db_session)
    teacher_id = seed.assignment.teacher_id
    teacher = await db_session.get(models.Teacher, teacher_id)
    membership = await _teacher_membership(db_session, teacher)

    async def inactive_ids() -> frozenset[int]:
        bundle = await load_snapshot(
            db_session,
            seed.organization.id,
            strategy=SchedulingStrategy.COMPLETE_GENERATION,
            now_utc=MOMENT,
            school_year_id=seed.year.id,
        )
        return bundle.snapshot.inactive_teacher_ids

    assert await inactive_ids() == frozenset()

    membership.teacher_access_mode = None
    membership.can_teach = False
    membership.can_admin = True
    await db_session.flush()
    assert await inactive_ids() == frozenset({teacher_id})

    membership.lifecycle_status = models.MembershipLifecycleStatus.archived
    membership.teacher_access_mode = models.TeacherAccessMode.scheduler_only
    membership.can_teach = True
    membership.can_admin = False
    await db_session.flush()
    assert await inactive_ids() == frozenset({teacher_id})

    membership.lifecycle_status = models.MembershipLifecycleStatus.active
    await db_session.flush()
    assert await inactive_ids() == frozenset()
