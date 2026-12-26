"""WBS 2.5-2.6: the engine reads the per-class module selection.

Covers the projection (selected modules, stable sequence, retired modules),
the shared planning loader, the lesson-log credit redirect, the year-reset
settlement and the adaptive recovery of history in a retired module.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import delete, func, select, update

from app import models, schemas
from app.scheduler.domain.debt import DebtOrigin
from app.scheduler.domain.demand import ExecutionEntry, ModuleCredit
from app.scheduler.domain.projection import ModuleRequirement
from app.scheduler.infrastructure.curriculum import sync_curricular_projection
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularDebt,
    CurricularDebtRevision,
    CurricularRequirement,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
    SchedulerRecoveryReservationV1,
)
from app.scheduler.infrastructure.operations import (
    OperationsError,
    adjust_class_progress,
    record_lesson_log,
)
from app.scheduler.infrastructure.progress import (
    load_executed_minutes,
    load_late_room,
    load_open_debt,
    load_planning_requirements,
    reconcile_assignment_requirements,
    record_debt,
    record_execution,
    revise_debt,
    settle_open_debt,
)
from app.scheduler.infrastructure.proposals import approve_proposal
from app.scheduler.infrastructure.queries import current_proposal
from app.scheduler.infrastructure.snapshot import SnapshotConfigurationError
from app.services import class_service
from tests._support.db_fixtures import create_teacher_profile
from tests._support.scheduler_v1 import (
    add_class_sharing_subject,
    add_lesson,
    add_version,
    lesson_interval,
    run_generation,
    run_job,
    seed_generatable_school,
    seed_published_baseline,
    set_stability_window,
)

pytestmark = pytest.mark.postgresql

MOMENT = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)


async def _add_module(db_session, seed, *, name: str, minutes: int, order: int):
    module = models.Module(
        organization_id=seed.organization.id,
        subject_id=seed.subject.id,
        name=name,
        required_minutes=minutes,
        order=order,
    )
    db_session.add(module)
    await db_session.flush()
    db_session.add(
        CurricularRequirement(
            organization_id=seed.organization.id,
            assignment_id=seed.assignment.id,
            module_id=module.id,
            sequence=order + 1,
            required_minutes=minutes,
        )
    )
    await db_session.flush()
    return module


async def _add_catalogue_module(db_session, seed, *, name: str, minutes: int, order: int):
    """Add a catalogue module without a projection requirement row."""
    module = models.Module(
        organization_id=seed.organization.id,
        subject_id=seed.subject.id,
        name=name,
        required_minutes=minutes,
        order=order,
    )
    db_session.add(module)
    await db_session.flush()
    return module


async def _requirement_row(db_session, seed, module_id: int):
    return await db_session.scalar(
        select(CurricularRequirement).where(
            CurricularRequirement.organization_id == seed.organization.id,
            CurricularRequirement.assignment_id == seed.assignment.id,
            CurricularRequirement.module_id == module_id,
        )
    )


async def _link(db_session, seed) -> models.ClassSubjectLink:
    return await db_session.scalar(
        select(models.ClassSubjectLink).where(
            models.ClassSubjectLink.organization_id == seed.organization.id,
            models.ClassSubjectLink.class_id == seed.class_.id,
            models.ClassSubjectLink.subject_id == seed.subject.id,
        )
    )


async def _select(db_session, seed, module_ids) -> None:
    link = await _link(db_session, seed)
    await db_session.execute(
        delete(models.class_subject_module).where(
            models.class_subject_module.c.organization_id == seed.organization.id,
            models.class_subject_module.c.class_subject_link_id == link.id,
        )
    )
    for module_id in module_ids:
        await db_session.execute(
            models.class_subject_module.insert().values(
                organization_id=seed.organization.id,
                class_subject_link_id=link.id,
                module_id=module_id,
            )
        )
    await db_session.flush()


async def _requirements(db_session, organization_id):
    return {
        module_id: (sequence, planned, required)
        for module_id, sequence, planned, required in (
            await db_session.execute(
                select(
                    CurricularRequirement.module_id,
                    CurricularRequirement.sequence,
                    CurricularRequirement.planned,
                    CurricularRequirement.required_minutes,
                )
                .where(CurricularRequirement.organization_id == organization_id)
                .order_by(CurricularRequirement.sequence)
            )
        ).all()
    }


async def _add_slice(db_session, seed, lesson, module_id: int, offset: int, minutes: int) -> None:
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            module_id=module_id,
            offset_minutes=offset,
            minutes=minutes,
        )
    )
    await db_session.flush()


async def test_projection_projects_only_selected_modules_with_stable_sequence(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_proj",
        clerk_org_id="cms_proj_org",
        module_minutes=60,
    )
    module_b = await _add_module(db_session, seed, name="B", minutes=80, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()

    await sync_curricular_projection(db_session, seed.organization.id, seed.year)
    await db_session.commit()

    assert await _requirements(db_session, seed.organization.id) == {
        seed.module.id: (seed.module.order + 1, True, 60),
        module_b.id: (module_b.order + 1, True, 80),
    }


async def test_retired_module_keeps_history_and_reselects(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_retire",
        clerk_org_id="cms_retire_org",
        module_minutes=60,
    )
    module_b = await _add_module(db_session, seed, name="B", minutes=60, order=2)
    module_c = await _add_module(db_session, seed, name="C", minutes=60, order=3)
    await _select(db_session, seed, [seed.module.id, module_b.id, module_c.id])
    await db_session.commit()

    await record_execution(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        ExecutionEntry(
            "lesson:b",
            1,
            seed.membership.id,
            "B taught",
            (ModuleCredit(module_b.id, 25),),
            recorded_at=MOMENT,
        ),
        planning_relevant=True,
    )
    await db_session.commit()

    await _select(db_session, seed, [seed.module.id])
    await db_session.commit()
    await sync_curricular_projection(db_session, seed.organization.id, seed.year)
    await db_session.commit()

    stored = await _requirements(db_session, seed.organization.id)
    assert stored[seed.module.id] == (seed.module.order + 1, True, 60)
    assert stored[module_b.id] == (module_b.order + 1, False, 60)
    assert module_c.id not in stored

    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()
    await sync_curricular_projection(db_session, seed.organization.id, seed.year)
    await db_session.commit()

    assert (await _requirements(db_session, seed.organization.id))[module_b.id] == (
        module_b.order + 1,
        True,
        60,
    )


async def test_link_without_selected_modules_raises_configuration_error(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_empty",
        clerk_org_id="cms_empty_org",
        module_minutes=60,
    )
    await _select(db_session, seed, [])
    await db_session.commit()

    with pytest.raises(SnapshotConfigurationError) as error:
        await sync_curricular_projection(db_session, seed.organization.id, seed.year)

    assert error.value.code == "CLASS_SUBJECT_WITHOUT_MODULES"


async def test_planning_loader_closes_a_retired_module_at_its_credit(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_plan",
        clerk_org_id="cms_plan_org",
        module_minutes=60,
    )
    module_b = await _add_module(db_session, seed, name="B", minutes=60, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()
    await record_execution(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        ExecutionEntry(
            "lesson:a",
            1,
            seed.membership.id,
            "A taught",
            (ModuleCredit(seed.module.id, 20),),
            recorded_at=MOMENT,
        ),
        planning_relevant=True,
    )
    await db_session.commit()

    await _select(db_session, seed, [module_b.id])
    await db_session.commit()
    await sync_curricular_projection(db_session, seed.organization.id, seed.year)
    await db_session.commit()

    planning, executed = await load_planning_requirements(
        db_session, seed.organization.id, [seed.assignment.id]
    )
    assert planning[seed.assignment.id] == (
        ModuleRequirement(seed.module.id, seed.module.order + 1, 20),
        ModuleRequirement(module_b.id, module_b.order + 1, 60),
    )
    assert executed[seed.assignment.id] == {seed.module.id: 20, module_b.id: 0}


async def test_a_log_after_retiring_a_module_credits_the_next_selected_module(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_ops",
        clerk_org_id="cms_ops_org",
        module_minutes=100,
    )
    module_b = await _add_module(db_session, seed, name="B", minutes=100, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()
    version = await add_version(db_session, seed, status="ACTIVE")

    first_start, first_end = lesson_interval(date(2026, 9, 7), 9)
    second_start, second_end = lesson_interval(date(2026, 9, 8), 9)
    first = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="lesson:1",
        school_date=date(2026, 9, 7),
        start=first_start,
        end=first_end,
    )
    second = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="lesson:2",
        school_date=date(2026, 9, 8),
        start=second_start,
        end=second_end,
    )
    await _add_slice(db_session, seed, first, seed.module.id, 0, 50)
    await _add_slice(db_session, seed, second, seed.module.id, 50, 50)
    await db_session.commit()

    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=first.id,
        status="COMPLETED",
        summary="Primeira aula.",
        notes=None,
        now_utc=first.ends_at,
        planning_relevant=True,
    )
    await db_session.commit()

    # Real selection change, with no projection sync before the next log.
    await _select(db_session, seed, [module_b.id])
    await db_session.commit()

    result = await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=second.id,
        status="COMPLETED",
        summary="Segunda aula.",
        notes=None,
        now_utc=second.ends_at,
        planning_relevant=True,
    )
    await db_session.commit()

    assert result["credited_minutes"] == 50
    executed = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert executed[seed.assignment.id] == {seed.module.id: 50, module_b.id: 50}


async def test_occurrence_requirements_ignore_a_retired_module(db_session):
    from app.scheduler.infrastructure import occurrences as occurrences_v1

    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_occ",
        clerk_org_id="cms_occ_org",
        module_minutes=60,
    )
    module_b = await _add_module(db_session, seed, name="B", minutes=60, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()

    await _select(db_session, seed, [module_b.id])
    await db_session.commit()

    planning, _ = await occurrences_v1.load_planning_requirements(
        db_session, seed.organization.id, [seed.assignment.id]
    )
    assert [module.module_id for module in planning[seed.assignment.id]] == [module_b.id]


async def test_year_reset_settlement_does_not_credit_a_retired_module(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_reset",
        clerk_org_id="cms_reset_org",
        module_minutes=60,
    )
    module_b = await _add_module(db_session, seed, name="B", minutes=60, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()
    await record_execution(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        ExecutionEntry(
            "lesson:a",
            1,
            seed.membership.id,
            "A taught",
            (ModuleCredit(seed.module.id, 20),),
            recorded_at=MOMENT,
        ),
        planning_relevant=True,
    )
    await db_session.commit()

    # Retire A by selection alone; the projection has not run yet.
    await _select(db_session, seed, [module_b.id])
    await db_session.commit()
    await record_debt(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        DebtOrigin(
            "occurrence:1",
            1,
            date(2026, 9, 22),
            30,
            seed.membership.id,
            "Missed lesson",
            recorded_at=MOMENT,
        ),
    )
    await db_session.commit()

    settled = await settle_open_debt(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        membership_id=seed.membership.id,
        reason="Reinício do ano",
        now_utc=MOMENT,
    )

    assert settled == 30
    executed = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert executed[seed.assignment.id] == {seed.module.id: 20, module_b.id: 30}


async def test_a_log_beyond_the_selected_curriculum_raises(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_cap",
        clerk_org_id="cms_cap_org",
        module_minutes=50,
    )
    module_b = await _add_module(db_session, seed, name="B", minutes=50, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()
    version = await add_version(db_session, seed, status="ACTIVE")

    first_start, first_end = lesson_interval(date(2026, 9, 7), 9)
    second_start, second_end = lesson_interval(date(2026, 9, 8), 9)
    first = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="lesson:1",
        school_date=date(2026, 9, 7),
        start=first_start,
        end=first_end,
    )
    second = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="lesson:2",
        school_date=date(2026, 9, 8),
        start=second_start,
        end=second_end,
    )
    await _add_slice(db_session, seed, first, seed.module.id, 0, 50)
    await _add_slice(db_session, seed, second, seed.module.id, 50, 50)
    await db_session.commit()

    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=first.id,
        status="COMPLETED",
        summary="Primeira aula.",
        notes=None,
        now_utc=first.ends_at,
        planning_relevant=True,
    )
    await db_session.commit()

    await _select(db_session, seed, [])
    await db_session.commit()

    with pytest.raises(OperationsError) as error:
        await record_lesson_log(
            db_session,
            seed.organization.id,
            membership_id=seed.membership.id,
            lesson_id=second.id,
            status="COMPLETED",
            summary="Sem capacidade.",
            notes=None,
            now_utc=second.ends_at,
            planning_relevant=True,
        )
    assert error.value.code == "lesson_without_slices"


async def test_a_new_selected_module_receives_the_redirected_credit(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_newmod",
        clerk_org_id="cms_newmod_org",
        module_minutes=50,
    )
    module_b = await _add_catalogue_module(db_session, seed, name="B", minutes=50, order=2)
    version = await add_version(db_session, seed, status="ACTIVE")
    start, end = lesson_interval(date(2026, 9, 7), 9)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="lesson:1",
        school_date=date(2026, 9, 7),
        start=start,
        end=end,
    )
    await _add_slice(db_session, seed, lesson, seed.module.id, 0, 50)
    await db_session.commit()

    # Retire A and select the new B, which has no projection row yet.
    await _select(db_session, seed, [module_b.id])
    await db_session.commit()

    result = await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status="COMPLETED",
        summary="Aula redirecionada.",
        notes=None,
        now_utc=lesson.ends_at,
        planning_relevant=True,
    )
    await db_session.commit()

    assert result["credited_minutes"] == 50
    executed = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert executed[seed.assignment.id] == {module_b.id: 50}
    row = await _requirement_row(db_session, seed, module_b.id)
    assert row is not None
    assert (row.planned, row.required_minutes, row.sequence) == (True, 50, module_b.order + 1)


async def test_reselecting_a_deleted_uncredited_module_logs_successfully(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_deleted",
        clerk_org_id="cms_deleted_org",
        module_minutes=50,
    )
    module_b = await _add_module(db_session, seed, name="B", minutes=50, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()
    await _select(db_session, seed, [seed.module.id])
    await db_session.commit()
    await sync_curricular_projection(db_session, seed.organization.id, seed.year)
    await db_session.commit()
    assert await _requirement_row(db_session, seed, module_b.id) is None

    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()

    version = await add_version(db_session, seed, status="ACTIVE")
    start, end = lesson_interval(date(2026, 9, 7), 9)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="lesson:1",
        school_date=date(2026, 9, 7),
        start=start,
        end=end,
    )
    await _add_slice(db_session, seed, lesson, module_b.id, 0, 50)
    await db_session.commit()

    result = await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status="COMPLETED",
        summary="Aula de B.",
        notes=None,
        now_utc=lesson.ends_at,
        planning_relevant=True,
    )
    await db_session.commit()

    assert result["credited_minutes"] == 50
    executed = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert executed[seed.assignment.id] == {seed.module.id: 0, module_b.id: 50}
    row = await _requirement_row(db_session, seed, module_b.id)
    assert row is not None and row.planned


async def test_manual_progress_accepts_a_selected_unprojected_module(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_manual_new",
        clerk_org_id="cms_manual_new_org",
        module_minutes=50,
    )
    module_b = await _add_catalogue_module(db_session, seed, name="B", minutes=50, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()

    handled = await adjust_class_progress(
        db_session,
        seed.organization.id,
        seed.class_.id,
        [schemas.ClassProgressUpdate(module_id=module_b.id, hours_completed=0.5)],
        membership_id=seed.membership.id,
        now_utc=MOMENT,
    )
    await db_session.commit()

    assert handled is True
    executed = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert executed[seed.assignment.id][module_b.id] == 30
    row = await _requirement_row(db_session, seed, module_b.id)
    assert row is not None and row.planned


async def test_year_reset_settlement_reaches_a_reselected_module(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_reset_new",
        clerk_org_id="cms_reset_new_org",
        module_minutes=50,
    )
    module_b = await _add_module(db_session, seed, name="B", minutes=50, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()
    await record_execution(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        ExecutionEntry(
            "lesson:a",
            1,
            seed.membership.id,
            "A taught",
            (ModuleCredit(seed.module.id, 50),),
            recorded_at=MOMENT,
        ),
        planning_relevant=True,
    )
    await db_session.commit()
    await record_debt(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        DebtOrigin(
            "occurrence:1",
            1,
            date(2026, 9, 22),
            20,
            seed.membership.id,
            "Missed lesson",
            recorded_at=MOMENT,
        ),
    )
    await db_session.commit()

    await _select(db_session, seed, [seed.module.id])
    await db_session.commit()
    await sync_curricular_projection(db_session, seed.organization.id, seed.year)
    await db_session.commit()
    assert await _requirement_row(db_session, seed, module_b.id) is None
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()

    settled = await settle_open_debt(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        membership_id=seed.membership.id,
        reason="Reinício do ano",
        now_utc=MOMENT,
    )

    assert settled == 20
    executed = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert executed[seed.assignment.id] == {seed.module.id: 50, module_b.id: 20}


async def test_reconcile_sees_a_pending_requirement_row(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_pending",
        clerk_org_id="cms_pending_org",
        module_minutes=50,
    )
    module_b = await _add_catalogue_module(db_session, seed, name="B", minutes=50, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()

    # A requirement row the session has not flushed yet (autoflush is off).
    db_session.add(
        CurricularRequirement(
            organization_id=seed.organization.id,
            assignment_id=seed.assignment.id,
            module_id=module_b.id,
            sequence=module_b.order + 1,
            required_minutes=50,
        )
    )

    await reconcile_assignment_requirements(db_session, seed.organization.id, seed.assignment.id)
    await db_session.commit()

    rows = (
        await db_session.scalars(
            select(CurricularRequirement).where(
                CurricularRequirement.organization_id == seed.organization.id,
                CurricularRequirement.assignment_id == seed.assignment.id,
                CurricularRequirement.module_id == module_b.id,
            )
        )
    ).all()
    assert len(rows) == 1


async def test_debt_on_a_selected_unprojected_module_is_accepted(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_debt_new",
        clerk_org_id="cms_debt_new_org",
        module_minutes=50,
    )
    module_b = await _add_catalogue_module(db_session, seed, name="B", minutes=50, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()

    debt_id = await record_debt(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        DebtOrigin(
            "occurrence:1",
            1,
            date(2026, 9, 22),
            80,
            seed.membership.id,
            "Missed lesson",
            recorded_at=MOMENT,
        ),
    )
    await db_session.commit()

    assert debt_id > 0
    row = await _requirement_row(db_session, seed, module_b.id)
    assert row is not None and row.planned


async def test_revise_debt_on_a_selected_unprojected_module_is_accepted(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_revise_new",
        clerk_org_id="cms_revise_new_org",
        module_minutes=50,
    )
    module_b = await _add_catalogue_module(db_session, seed, name="B", minutes=50, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()
    debt_id = await record_debt(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        DebtOrigin(
            "occurrence:1",
            1,
            date(2026, 9, 22),
            40,
            seed.membership.id,
            "Missed lesson",
            recorded_at=MOMENT,
        ),
    )
    await db_session.commit()

    revision_id = await revise_debt(
        db_session,
        seed.organization.id,
        seed.year.id,
        debt_id,
        origin="manual:1",
        revision=1,
        delta_minutes=20,
        author_id=seed.membership.id,
        reason="Add missed minutes",
        recorded_at=MOMENT,
    )
    await db_session.commit()

    assert revision_id > 0


async def test_repeated_and_reversed_redirected_credit_stays_stable(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_repeat",
        clerk_org_id="cms_repeat_org",
        module_minutes=50,
    )
    module_b = await _add_catalogue_module(db_session, seed, name="B", minutes=50, order=2)
    version = await add_version(db_session, seed, status="ACTIVE")
    start, end = lesson_interval(date(2026, 9, 7), 9)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="lesson:1",
        school_date=date(2026, 9, 7),
        start=start,
        end=end,
    )
    await _add_slice(db_session, seed, lesson, seed.module.id, 0, 50)
    await db_session.commit()

    await _select(db_session, seed, [module_b.id])
    await db_session.commit()

    async def log(status: str) -> dict:
        outcome = await record_lesson_log(
            db_session,
            seed.organization.id,
            membership_id=seed.membership.id,
            lesson_id=lesson.id,
            status=status,
            summary="Aula.",
            notes=None,
            now_utc=lesson.ends_at,
            planning_relevant=status == "OCCURRENCE",
        )
        await db_session.commit()
        return outcome

    first = await log("COMPLETED")
    repeat = await log("COMPLETED")
    await log("OCCURRENCE")
    again = await log("COMPLETED")

    assert first["credited_minutes"] == 50
    assert repeat["credited_minutes"] == 0
    assert again["credited_minutes"] == 50
    executed = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert executed[seed.assignment.id] == {module_b.id: 50}


async def test_stale_reselection_overrides_the_projection_flag(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_stale",
        clerk_org_id="cms_stale_org",
        module_minutes=60,
    )
    module_b = await _add_module(db_session, seed, name="B", minutes=60, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()

    requirement = await db_session.scalar(
        select(CurricularRequirement).where(
            CurricularRequirement.organization_id == seed.organization.id,
            CurricularRequirement.assignment_id == seed.assignment.id,
            CurricularRequirement.module_id == seed.module.id,
        )
    )
    requirement.planned = False  # stale flag from an older projection
    await db_session.commit()

    planning, _ = await load_planning_requirements(
        db_session, seed.organization.id, [seed.assignment.id]
    )
    assert planning[seed.assignment.id] == (
        ModuleRequirement(seed.module.id, seed.module.order + 1, 60),
        ModuleRequirement(module_b.id, module_b.order + 1, 60),
    )


async def test_retire_credit_next_reselect_generates_and_approves(db_session, monkeypatch):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_resel",
        clerk_org_id="cms_resel_org",
        module_minutes=100,
    )
    module_b = await _add_module(db_session, seed, name="B", minutes=100, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()
    await seed_published_baseline(db_session, seed)
    previous_version_id = int(seed.state.active_schedule_version_id)

    a_lessons = await _lessons_with_module(db_session, seed, previous_version_id, seed.module.id)
    assert len(a_lessons) >= 2
    first, second = a_lessons[0], a_lessons[1]

    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=first.id,
        status="COMPLETED",
        summary="Aula de A.",
        notes=None,
        now_utc=first.ends_at,
        planning_relevant=True,
    )
    await db_session.commit()

    await _select(db_session, seed, [module_b.id])
    await db_session.commit()

    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=second.id,
        status="COMPLETED",
        summary="Aula depois de retirar A.",
        notes=None,
        now_utc=second.ends_at,
        planning_relevant=True,
    )
    await db_session.commit()

    ledger = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert ledger[seed.assignment.id] == {seed.module.id: 50, module_b.id: 50}

    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()
    await run_generation(db_session, monkeypatch, seed, key="cms-reselect")
    await db_session.refresh(seed.state)
    new_version_id = int(seed.state.active_schedule_version_id)
    assert new_version_id != previous_version_id

    after = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert after[seed.assignment.id] == {seed.module.id: 50, module_b.id: 50}
    retained = await _lessons_with_module(db_session, seed, new_version_id, seed.module.id)
    assert {first.stable_key, second.stable_key} <= {row.stable_key for row in retained}


async def test_generation_omits_a_retired_module_and_keeps_the_ledger(db_session, monkeypatch):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_gen",
        clerk_org_id="cms_gen_org",
        module_minutes=100,
    )
    module_b = await _add_module(db_session, seed, name="B", minutes=100, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()
    await seed_published_baseline(db_session, seed)
    previous_version_id = int(seed.state.active_schedule_version_id)

    lesson = await _first_lesson_with_module(db_session, seed, previous_version_id, seed.module.id)
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status="COMPLETED",
        summary="Aula do módulo retirado.",
        notes=None,
        now_utc=lesson.ends_at,
        planning_relevant=True,
    )
    await db_session.commit()

    await _select(db_session, seed, [module_b.id])
    await db_session.commit()
    await run_generation(db_session, monkeypatch, seed, key="cms-retire")
    await db_session.refresh(seed.state)
    new_version_id = int(seed.state.active_schedule_version_id)
    assert new_version_id != previous_version_id

    by_module = {
        module_id: int(minutes)
        for module_id, minutes in (
            await db_session.execute(
                select(
                    SchedulerLessonSliceV1.module_id,
                    func.sum(SchedulerLessonSliceV1.minutes),
                )
                .join(
                    SchedulerLessonV1,
                    SchedulerLessonV1.id == SchedulerLessonSliceV1.lesson_id,
                )
                .where(SchedulerLessonV1.version_id == new_version_id)
                .group_by(SchedulerLessonSliceV1.module_id)
            )
        ).all()
    }
    assert by_module.get(seed.module.id, 0) == 50  # only the copied history
    assert by_module.get(module_b.id, 0) == 100

    executed = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert executed[seed.assignment.id][seed.module.id] == 50


async def _set_class_subject_modules(db_session, seed, module_ids) -> None:
    """Change the class-subject module selection through the service that the API uses."""
    await class_service.update_class_subject(
        db_session,
        seed.class_.id,
        seed.subject.id,
        schemas.ClassSubjectUpdate(module_ids=module_ids),
        seed.organization.id,
        changed_by_membership_id=seed.membership.id,
    )
    await db_session.commit()


async def _mark_gap(db_session, seed, lesson) -> None:
    """Log one lesson as an absence and decide it as a GAP, which opens debt."""
    from app.scheduler.infrastructure import occurrences as occurrences_v1

    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status="OCCURRENCE",
        summary="Falta registada.",
        notes=None,
        now_utc=lesson.ends_at,
        planning_relevant=True,
    )
    await db_session.commit()

    items = (await occurrences_v1.list_occurrences(db_session, seed.organization.id))["items"]
    item = next(row for row in items if row["lesson_db_id"] == lesson.id)
    await occurrences_v1.update_occurrence(
        db_session,
        seed.organization.id,
        item["id"],
        schemas.LessonOccurrenceUpdate(
            status=models.LessonOccurrenceStatus.GAP, version=item["version"]
        ),
        decided_by_membership_id=seed.membership.id,
        now_utc=lesson.ends_at,
    )
    await db_session.commit()


async def _publish_then_retire_a_after_gap(db_session, seed):
    """Publish a baseline, log A's second lesson as a GAP, then retire module A.

    Returns module B, the GAP lesson and the id of the published baseline version.
    """
    module_b = await _add_module(db_session, seed, name="B", minutes=100, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()
    await seed_published_baseline(db_session, seed)
    previous_version_id = int(seed.state.active_schedule_version_id)

    a_lessons = await _lessons_with_module(db_session, seed, previous_version_id, seed.module.id)
    assert len(a_lessons) >= 2
    taught, absence = a_lessons[0], a_lessons[1]

    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=taught.id,
        status="COMPLETED",
        summary="Aula dada de A.",
        notes=None,
        now_utc=taught.ends_at,
        planning_relevant=True,
    )
    await db_session.commit()

    await _mark_gap(db_session, seed, absence)
    await _set_class_subject_modules(db_session, seed, [module_b.id])
    return module_b, absence, previous_version_id


async def test_retiring_a_module_annuls_its_open_debt_and_the_update_approves(
    db_session, monkeypatch
):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_annul",
        clerk_org_id="cms_annul_org",
        module_minutes=100,
    )
    _, absence, previous_version_id = await _publish_then_retire_a_after_gap(db_session, seed)

    open_minutes, _ = await load_open_debt(db_session, seed.organization.id, [seed.assignment.id])
    assert open_minutes == {}
    debt = await db_session.scalar(
        select(CurricularDebt).where(CurricularDebt.assignment_id == seed.assignment.id)
    )
    assert debt.created_minutes == 50
    revisions = (
        await db_session.scalars(
            select(CurricularDebtRevision).where(CurricularDebtRevision.debt_id == debt.id)
        )
    ).all()
    assert [row.delta_minutes for row in revisions] == [-50]
    log = await db_session.scalar(
        select(SchedulerLessonLogV1).where(SchedulerLessonLogV1.lesson_id == absence.id)
    )
    assert log is not None
    assert log.decision == "GAP"

    await run_generation(db_session, monkeypatch, seed, key="cms-retire-annul")
    await db_session.refresh(seed.state)
    assert int(seed.state.active_schedule_version_id) != previous_version_id


async def test_retiring_a_module_releases_recovery_planned_for_its_annulled_debt(
    db_session, monkeypatch
):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_reserved",
        clerk_org_id="cms_reserved_org",
        module_minutes=100,
    )
    module_b = await _add_module(db_session, seed, name="B", minutes=100, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()
    await seed_published_baseline(db_session, seed)
    previous_version_id = int(seed.state.active_schedule_version_id)
    a_lessons = await _lessons_with_module(db_session, seed, previous_version_id, seed.module.id)
    await _mark_gap(db_session, seed, a_lessons[1])
    await run_generation(db_session, monkeypatch, seed, key="cms-reserved-before")

    debt = await db_session.scalar(
        select(CurricularDebt).where(CurricularDebt.assignment_id == seed.assignment.id)
    )
    reserved_before = await db_session.scalar(
        select(func.coalesce(func.sum(SchedulerRecoveryReservationV1.minutes), 0)).where(
            SchedulerRecoveryReservationV1.debt_id == debt.id
        )
    )
    assert reserved_before == 50

    await _set_class_subject_modules(db_session, seed, [module_b.id])

    reserved_after = await db_session.scalar(
        select(func.coalesce(func.sum(SchedulerRecoveryReservationV1.minutes), 0)).where(
            SchedulerRecoveryReservationV1.debt_id == debt.id
        )
    )
    assert reserved_after == 0
    await run_generation(db_session, monkeypatch, seed, key="cms-reserved-after")


async def test_re_marking_a_retired_module_does_not_revive_its_annulled_debt(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_remark",
        clerk_org_id="cms_remark_org",
        module_minutes=100,
    )
    module_b, _, _ = await _publish_then_retire_a_after_gap(db_session, seed)

    await _set_class_subject_modules(db_session, seed, [seed.module.id, module_b.id])

    open_minutes, _ = await load_open_debt(db_session, seed.organization.id, [seed.assignment.id])
    assert open_minutes == {}


async def test_retiring_a_module_leaves_the_open_debt_of_another_module(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_other",
        clerk_org_id="cms_other_org",
        module_minutes=100,
    )
    module_b = await _add_module(db_session, seed, name="B", minutes=100, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()
    await seed_published_baseline(db_session, seed)
    version_id = int(seed.state.active_schedule_version_id)

    lesson_b = await _first_lesson_with_module(db_session, seed, version_id, module_b.id)
    await _mark_gap(db_session, seed, lesson_b)
    open_before, _ = await load_open_debt(db_session, seed.organization.id, [seed.assignment.id])
    assert sum(open_before.values()) == 50

    await _set_class_subject_modules(db_session, seed, [module_b.id])

    open_after, _ = await load_open_debt(db_session, seed.organization.id, [seed.assignment.id])
    assert open_after == open_before


async def test_logged_absence_in_a_retired_module_generates_and_approves(db_session, monkeypatch):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_abs",
        clerk_org_id="cms_abs_org",
        module_minutes=100,
    )
    # This scenario tests the retired-module history, not the stability window.
    await set_stability_window(db_session, seed, 0)
    module_b, absence, previous_version_id = await _publish_then_retire_a_after_gap(
        db_session, seed
    )

    await run_generation(db_session, monkeypatch, seed, key="cms-absence")
    await db_session.refresh(seed.state)
    new_version_id = int(seed.state.active_schedule_version_id)
    assert new_version_id != previous_version_id

    retained = await _lessons_with_module(db_session, seed, new_version_id, seed.module.id)
    absence_copy = next(row for row in retained if row.stable_key == absence.stable_key)
    slices = (
        await db_session.scalars(
            select(SchedulerLessonSliceV1)
            .where(SchedulerLessonSliceV1.lesson_id == absence_copy.id)
            .order_by(SchedulerLessonSliceV1.offset_minutes)
        )
    ).all()
    assert [(row.module_id, row.offset_minutes, row.minutes) for row in slices] == [
        (seed.module.id, 50, 50)
    ]

    ledger = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert ledger[seed.assignment.id] == {seed.module.id: 50, module_b.id: 0}


async def test_future_protected_excess_is_released_on_a_curriculum_change(db_session, monkeypatch):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_protected",
        clerk_org_id="cms_protected_org",
        module_minutes=100,
    )
    module_b = await _add_module(db_session, seed, name="B", minutes=100, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()
    await seed_published_baseline(db_session, seed)
    previous_version_id = int(seed.state.active_schedule_version_id)
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            repair_stability_window_days=60,
        )
    )
    await db_session.commit()

    first = await _first_lesson_with_module(db_session, seed, previous_version_id, seed.module.id)
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=first.id,
        status="COMPLETED",
        summary="Aula de A.",
        notes=None,
        now_utc=first.ends_at,
        planning_relevant=True,
    )
    await db_session.commit()

    await _select(db_session, seed, [module_b.id])
    await db_session.commit()
    await run_generation(db_session, monkeypatch, seed, key="cms-protected")
    await db_session.refresh(seed.state)
    new_version_id = int(seed.state.active_schedule_version_id)
    assert new_version_id != previous_version_id

    by_module = {
        module_id: int(minutes)
        for module_id, minutes in (
            await db_session.execute(
                select(
                    SchedulerLessonSliceV1.module_id,
                    func.sum(SchedulerLessonSliceV1.minutes),
                )
                .join(
                    SchedulerLessonV1,
                    SchedulerLessonV1.id == SchedulerLessonSliceV1.lesson_id,
                )
                .where(SchedulerLessonV1.version_id == new_version_id)
                .group_by(SchedulerLessonSliceV1.module_id)
            )
        ).all()
    }
    assert by_module.get(seed.module.id, 0) == 50  # only the registered history
    assert by_module.get(module_b.id, 0) == 100

    ledger = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert ledger[seed.assignment.id][seed.module.id] == 50
    retained = await _lessons_with_module(db_session, seed, new_version_id, seed.module.id)
    assert first.stable_key in {row.stable_key for row in retained}


async def test_past_lessons_stay_as_history_without_credit_when_their_module_leaves(
    db_session, monkeypatch
):
    """W11/W22: a past lesson of a module that left the class is kept, never credited, warned once."""
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="cms_past",
        clerk_org_id="cms_past_org",
        module_minutes=100,
    )
    module_b = await _add_module(db_session, seed, name="B", minutes=100, order=2)
    await _select(db_session, seed, [seed.module.id, module_b.id])
    await db_session.commit()
    await seed_published_baseline(db_session, seed)
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            repair_stability_window_days=60,
        )
    )
    await db_session.commit()
    later = datetime(2026, 9, 15, 8, 0, tzinfo=UTC)
    before = await _lesson_facts(db_session, seed, later)

    await _select(db_session, seed, [module_b.id])
    await db_session.commit()
    await run_job(db_session, monkeypatch, seed, key="cms-past", now=later)
    proposal = await current_proposal(db_session, seed.organization.id)
    assert proposal is not None
    await approve_proposal(
        db_session,
        organization_id=seed.organization.id,
        proposal_id=proposal["proposal_id"],
        decided_by_membership_id=seed.membership.id,
        now_utc=later,
    )

    # Lessons 1 and 2 teach the module that left: kept as they were, no credit, one warning each.
    assert proposal["warnings"] == ["PAST_LESSON_WITHOUT_CREDIT"] * 2
    assert await _lesson_facts(db_session, seed, later) == before
    executed = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert executed[seed.assignment.id] == {module_b.id: 0}


async def _lesson_facts(db_session, seed, now: datetime) -> list[tuple]:
    """Key, start, end, teacher and module slices of the active version's lessons started by ``now``."""
    version_id = int(seed.state.active_schedule_version_id)
    rows = (
        await db_session.execute(
            select(SchedulerLessonV1, SchedulerLessonSliceV1)
            .join(SchedulerLessonSliceV1, SchedulerLessonSliceV1.lesson_id == SchedulerLessonV1.id)
            .where(
                SchedulerLessonV1.organization_id == seed.organization.id,
                SchedulerLessonV1.version_id == version_id,
                SchedulerLessonV1.starts_at <= now,
            )
            .order_by(SchedulerLessonV1.starts_at, SchedulerLessonV1.id)
        )
    ).all()
    return [
        (
            lesson.stable_key,
            lesson.starts_at,
            lesson.ends_at,
            lesson.teacher_id,
            piece.module_id,
            piece.minutes,
        )
        for lesson, piece in rows
    ]


async def _lessons_with_module(
    db_session, seed, version_id: int, module_id: int
) -> list[SchedulerLessonV1]:
    lessons = (
        await db_session.scalars(
            select(SchedulerLessonV1)
            .where(
                SchedulerLessonV1.organization_id == seed.organization.id,
                SchedulerLessonV1.version_id == version_id,
            )
            .order_by(SchedulerLessonV1.starts_at, SchedulerLessonV1.id)
        )
    ).all()
    slices = (
        await db_session.scalars(
            select(SchedulerLessonSliceV1).where(
                SchedulerLessonSliceV1.lesson_id.in_([row.id for row in lessons])
            )
        )
    ).all()
    owners: dict[int, set[int]] = {}
    for row in slices:
        owners.setdefault(row.lesson_id, set()).add(row.module_id)
    return [lesson for lesson in lessons if module_id in owners.get(lesson.id, set())]


async def _first_lesson_with_module(
    db_session, seed, version_id: int, module_id: int
) -> SchedulerLessonV1:
    matches = await _lessons_with_module(db_session, seed, version_id, module_id)
    if not matches:
        raise AssertionError("No lesson references the requested module.")
    return matches[0]


async def _publish_two_classes(db_session, *, name: str):
    """Two classes with the same subject and a published schedule; returns the second one."""
    seed = await seed_generatable_school(
        db_session, clerk_user_id=name, clerk_org_id=f"{name}_org", module_minutes=100
    )
    second_class, second_assignment, _ = await add_class_sharing_subject(
        db_session, seed, name="Segunda", module_minutes=100
    )
    await db_session.commit()
    await seed_published_baseline(db_session, seed)
    lessons = await _lessons_of(db_session, seed, second_assignment.id)
    assert len(lessons) == 2
    return seed, second_class, second_assignment, lessons


async def _lessons_of(db_session, seed, assignment_id: int) -> list[SchedulerLessonV1]:
    """Lessons of one assignment in the active version, in date order."""
    await db_session.refresh(seed.state)
    return list(
        (
            await db_session.scalars(
                select(SchedulerLessonV1)
                .where(
                    SchedulerLessonV1.version_id == int(seed.state.active_schedule_version_id),
                    SchedulerLessonV1.assignment_id == assignment_id,
                )
                .order_by(SchedulerLessonV1.starts_at)
            )
        ).all()
    )


async def _remove_subject(db_session, seed, class_id: int) -> None:
    await class_service.remove_class_subject(
        db_session,
        class_id,
        seed.subject.id,
        seed.organization.id,
        changed_by_membership_id=seed.membership.id,
    )
    await db_session.commit()


async def test_a_subject_removed_from_a_published_class_leaves_the_plan(db_session, monkeypatch):
    """Its given lesson stays with credit; the hours not given yet are never placed again."""
    seed, second_class, second_assignment, (taught, future) = await _publish_two_classes(
        db_session, name="cms_removed"
    )
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=taught.id,
        status="COMPLETED",
        summary="Aula dada antes de a disciplina sair.",
        notes=None,
        now_utc=taught.ends_at,
        planning_relevant=True,
    )
    await db_session.commit()

    await _remove_subject(db_session, seed, second_class.id)

    planning, executed = await load_planning_requirements(
        db_session, seed.organization.id, [seed.assignment.id, second_assignment.id]
    )
    assert [row.required_minutes for row in planning[second_assignment.id]] == [50]
    assert executed[second_assignment.id] == {seed.module.id: 50}
    assert [row.required_minutes for row in planning[seed.assignment.id]] == [100]

    await run_generation(db_session, monkeypatch, seed, key="cms-removed")
    kept = await _lessons_of(db_session, seed, second_assignment.id)
    assert [row.stable_key for row in kept] == [taught.stable_key]
    assert future.stable_key not in {row.stable_key for row in kept}
    assert len(await _lessons_of(db_session, seed, seed.assignment.id)) == 2


async def test_a_lesson_given_before_the_subject_left_can_be_recorded_later(db_session):
    seed, second_class, second_assignment, (taught, _) = await _publish_two_classes(
        db_session, name="cms_removed_late"
    )
    await _remove_subject(db_session, seed, second_class.id)

    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=taught.id,
        status="COMPLETED",
        summary="Sumário escrito depois de a disciplina sair.",
        notes=None,
        now_utc=taught.ends_at,
        planning_relevant=True,
    )
    await db_session.commit()

    planning, executed = await load_planning_requirements(
        db_session, seed.organization.id, [second_assignment.id]
    )
    assert executed[second_assignment.id] == {seed.module.id: 50}
    assert [row.required_minutes for row in planning[second_assignment.id]] == [50]


async def test_late_lessons_of_a_removed_subject_share_the_hours_of_the_class(db_session):
    """Two teachers gave the module: together they never pass the hours that the class has."""
    seed, second_class, second_assignment, _ = await _publish_two_classes(
        db_session, name="cms_removed_shared"
    )
    teacher = await create_teacher_profile(db_session, organization_id=seed.organization.id)
    owner = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=second_class.id,
        subject_id=seed.subject.id,
        teacher_id=teacher.id,
    )
    db_session.add(owner)
    await db_session.flush()
    db_session.add(
        CurricularRequirement(
            organization_id=seed.organization.id,
            assignment_id=owner.id,
            module_id=seed.module.id,
            sequence=1,
            required_minutes=50,
        )
    )
    await db_session.flush()

    async def give(assignment_id: int) -> None:
        await record_execution(
            db_session,
            seed.organization.id,
            seed.year.id,
            assignment_id,
            ExecutionEntry(
                f"given:{assignment_id}",
                1,
                seed.membership.id,
                "Aula dada.",
                (ModuleCredit(seed.module.id, 50),),
                recorded_at=MOMENT,
            ),
            planning_relevant=True,
        )
        await db_session.commit()

    async def late_room() -> dict[int, dict[int, int]]:
        both = [second_assignment.id, owner.id]
        return await load_late_room(db_session, seed.organization.id, both)

    await give(owner.id)
    await _remove_subject(db_session, seed, second_class.id)

    left = {seed.module.id: 50}
    assert await late_room() == {second_assignment.id: left, owner.id: left}
    await give(second_assignment.id)
    assert await late_room() == {second_assignment.id: {}, owner.id: {}}


async def test_a_class_in_another_grade_gives_no_late_room(db_session):
    seed, second_class, second_assignment, _ = await _publish_two_classes(
        db_session, name="cms_other_grade"
    )
    second_class.grade_level = 11
    await db_session.commit()

    late = await load_late_room(db_session, seed.organization.id, [second_assignment.id])
    assert late == {}


async def test_removing_a_subject_annuls_its_open_debt_and_the_update_approves(
    db_session, monkeypatch
):
    seed, second_class, second_assignment, (absence, _) = await _publish_two_classes(
        db_session, name="cms_removed_debt"
    )
    await _mark_gap(db_session, seed, absence)
    assignments = [second_assignment.id]
    assert (await load_open_debt(db_session, seed.organization.id, assignments))[0] != {}

    await _remove_subject(db_session, seed, second_class.id)

    assert (await load_open_debt(db_session, seed.organization.id, assignments))[0] == {}
    previous_version_id = int(seed.state.active_schedule_version_id)
    await run_generation(db_session, monkeypatch, seed, key="cms-removed-debt")
    assert int(seed.state.active_schedule_version_id) != previous_version_id


async def test_a_generation_repairs_a_subject_that_left_before_with_open_debt(
    db_session, monkeypatch
):
    """The link went away without touching the plan, as every removal did until now."""
    seed, second_class, second_assignment, (absence, _) = await _publish_two_classes(
        db_session, name="cms_removed_before"
    )
    await _mark_gap(db_session, seed, absence)
    await db_session.execute(
        delete(models.ClassSubjectLink).where(models.ClassSubjectLink.class_id == second_class.id)
    )
    await db_session.commit()

    await run_generation(db_session, monkeypatch, seed, key="cms-removed-before")

    kept = await _lessons_of(db_session, seed, second_assignment.id)
    assert [row.stable_key for row in kept] == [absence.stable_key]
    open_debt, _ = await load_open_debt(db_session, seed.organization.id, [second_assignment.id])
    assert open_debt == {}
    revision = await db_session.scalar(select(CurricularDebtRevision))
    assert (revision.delta_minutes, revision.author_membership_id) == (-50, seed.membership.id)


@pytest.mark.parametrize(
    ("class_id", "change"),
    [
        (models.ClassSubjectLink.class_id, {"teacher_id": None}),
        (models.Class.id, {"grade_level": 11}),
    ],
    ids=["without a teacher", "class in another grade"],
)
async def test_a_subject_still_in_the_class_keeps_its_hours_and_debt(db_session, class_id, change):
    """Only a subject that left the class is closed."""
    seed, second_class, second_assignment, (absence, _) = await _publish_two_classes(
        db_session, name="cms_still_in"
    )
    await _mark_gap(db_session, seed, absence)
    await db_session.execute(
        update(class_id.class_).where(class_id == second_class.id).values(change)
    )
    await sync_curricular_projection(
        db_session, seed.organization.id, seed.year, membership_id=seed.membership.id
    )

    planned = await db_session.scalars(
        select(CurricularRequirement.planned).where(
            CurricularRequirement.assignment_id == second_assignment.id
        )
    )
    assert planned.all() == [True]
    open_debt, _ = await load_open_debt(db_session, seed.organization.id, [second_assignment.id])
    assert list(open_debt.values()) == [50]


async def test_a_subject_back_in_the_class_is_planned_again(db_session):
    seed, second_class, second_assignment, _ = await _publish_two_classes(
        db_session, name="cms_removed_back"
    )
    await _remove_subject(db_session, seed, second_class.id)
    db_session.add(
        models.ClassSubjectLink(
            organization_id=seed.organization.id,
            class_id=second_class.id,
            subject_id=seed.subject.id,
            grade_level=second_class.grade_level,
            teacher_id=seed.assignment.teacher_id,
        )
    )
    await db_session.commit()
    await class_service.update_class_subject(
        db_session,
        second_class.id,
        seed.subject.id,
        schemas.ClassSubjectUpdate(module_ids=[seed.module.id]),
        seed.organization.id,
        changed_by_membership_id=seed.membership.id,
    )
    await db_session.commit()

    planning, _ = await load_planning_requirements(
        db_session, seed.organization.id, [second_assignment.id]
    )
    assert [row.required_minutes for row in planning[second_assignment.id]] == [100]
