"""WBS 2.3.2/2.3.4/2.4.1: the engine reads the class grid and its demand."""

from datetime import date

from sqlalchemy import delete, select

from app import models
from app.scheduler.composition import generate_schedule
from app.scheduler.domain.candidate import SchedulingStrategy, UnavailableResource
from app.scheduler.domain.capacity import aggregate_capacity_check
from app.scheduler.infrastructure.curriculum import sync_curricular_projection
from app.scheduler.infrastructure.snapshot import load_snapshot
from tests._support.scheduler_v1 import MOMENT, seed_generatable_school

AULAS = 2
ADDITIONAL = 0


async def _monday_timeslot(db, seed):
    return await db.scalar(
        select(models.Timeslot).where(
            models.Timeslot.organization_id == seed.organization.id,
            models.Timeslot.day_of_week == 0,
        )
    )


async def _class_snapshot(db, seed):
    return await load_snapshot(
        db,
        seed.organization.id,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )


async def _submit_class_grid(db, organization_id, class_, timeslot_id, mark=None):
    """Submit the class grid with Aulas everywhere; ``timeslot_id`` is blank or carries ``mark``."""
    class_.availability_submitted = True
    timeslot_ids = (
        await db.scalars(
            select(models.Timeslot.id).where(models.Timeslot.organization_id == organization_id)
        )
    ).all()
    for current_id in timeslot_ids:
        if current_id == timeslot_id and mark is None:
            continue
        db.add(
            models.ClassAvailability(
                organization_id=organization_id,
                class_id=class_.id,
                timeslot_id=current_id,
                score=mark if current_id == timeslot_id else AULAS,
            )
        )
    await db.commit()


async def _set_class_score(db, seed, timeslot_id, score):
    """``None`` leaves the block blank (formerly Impossível); 0 is Adicionais."""
    await _submit_class_grid(db, seed.organization.id, seed.class_, timeslot_id, score)


async def test_an_impossible_class_block_is_a_hard_class_unavailability(db_session):
    seed = await seed_generatable_school(db_session, clerk_org_id="class_avail_hard")
    await db_session.commit()
    monday = await _monday_timeslot(db_session, seed)
    await _set_class_score(db_session, seed, monday.id, None)

    bundle = await _class_snapshot(db_session, seed)

    blocked = [
        row
        for row in bundle.snapshot.unavailable
        if row.resource_type is UnavailableResource.CLASS and row.resource_id == seed.class_.id
    ]
    assert blocked
    assert all(row.period.school_date.weekday() == 0 for row in blocked)
    assert not any(
        row.resource_type is UnavailableResource.CLASS for row in bundle.snapshot.soft_unavailable
    )


async def test_an_avoid_class_block_is_a_soft_class_unavailability(db_session):
    seed = await seed_generatable_school(db_session, clerk_org_id="class_avail_avoid")
    await db_session.commit()
    monday = await _monday_timeslot(db_session, seed)
    await _set_class_score(db_session, seed, monday.id, ADDITIONAL)

    bundle = await _class_snapshot(db_session, seed)

    soft = [
        row
        for row in bundle.snapshot.soft_unavailable
        if row.resource_type is UnavailableResource.CLASS and row.resource_id == seed.class_.id
    ]
    assert soft
    assert all(row.period.school_date.weekday() == 0 for row in soft)
    assert not any(
        row.resource_type is UnavailableResource.CLASS for row in bundle.snapshot.unavailable
    )


async def test_an_archived_class_keeps_its_grid_out_of_the_snapshot(db_session):
    seed = await seed_generatable_school(db_session, clerk_org_id="class_avail_archived")
    await db_session.commit()
    monday = await _monday_timeslot(db_session, seed)
    await _set_class_score(db_session, seed, monday.id, None)
    seed.class_.is_archived = True
    await db_session.commit()

    bundle = await _class_snapshot(db_session, seed)

    assert not any(
        row.resource_type is UnavailableResource.CLASS for row in bundle.snapshot.unavailable
    )


async def test_generation_never_places_a_class_lesson_in_its_impossible_block(db_session):
    seed = await seed_generatable_school(
        db_session, clerk_org_id="class_avail_generation", module_minutes=50
    )
    await db_session.commit()
    monday = await _monday_timeslot(db_session, seed)
    await _set_class_score(db_session, seed, monday.id, None)

    bundle = await _class_snapshot(db_session, seed)
    result = generate_schedule(bundle.snapshot, bundle.periods, time_limit_seconds=5)

    assert result.outcome == "COMPLETE"
    assert result.report is not None and result.report.valid
    assert result.candidate is not None
    assert all(lesson.period.school_date.weekday() != 0 for lesson in result.candidate.lessons)


async def test_class_availability_applies_to_every_joint_member(db_session):
    """A member's impossible block removes the shared period from the joint unit."""
    from app.scheduler.domain.capacity import eligible_periods
    from tests._support.scheduler_v1 import seed_joint_school

    seed = await seed_joint_school(db_session)
    await db_session.commit()
    monday = await db_session.scalar(
        select(models.Timeslot).where(
            models.Timeslot.organization_id == seed.base.organization.id,
            models.Timeslot.day_of_week == 0,
        )
    )
    await _submit_class_grid(db_session, seed.base.organization.id, seed.second_class, monday.id)

    bundle = await load_snapshot(
        db_session,
        seed.base.organization.id,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        now_utc=MOMENT,
        school_year_id=seed.base.year.id,
    )
    joint = next(row for row in bundle.snapshot.assignments if len(row.class_ids) > 1)
    blocked = [
        row
        for row in bundle.snapshot.unavailable
        if row.resource_type is UnavailableResource.CLASS
        and row.resource_id == seed.second_class.id
    ]
    assert blocked
    assert all(row.period.school_date.weekday() == 0 for row in blocked)
    # The second member's grid applies to the joint unit as a whole.
    assert all(
        period.school_date.weekday() != 0
        for period in eligible_periods(bundle.snapshot, joint, bundle.periods)
    )


async def test_class_deficit_honours_the_selected_modules(db_session):
    """WBS 2.4.1 compatibility: residual demand follows the selected modules."""
    seed = await seed_generatable_school(
        db_session,
        clerk_org_id="class_avail_selection",
        module_minutes=50,
        preferred_end_date=date(2026, 9, 7),
    )
    module_b = models.Module(
        organization_id=seed.organization.id,
        subject_id=seed.subject.id,
        name="Módulo B",
        required_minutes=100,
        order=2,
    )
    db_session.add(module_b)
    await db_session.flush()
    link = await db_session.scalar(
        select(models.ClassSubjectLink).where(
            models.ClassSubjectLink.organization_id == seed.organization.id,
            models.ClassSubjectLink.class_id == seed.class_.id,
            models.ClassSubjectLink.subject_id == seed.subject.id,
        )
    )
    await db_session.execute(
        delete(models.class_subject_module).where(
            models.class_subject_module.c.organization_id == seed.organization.id,
            models.class_subject_module.c.class_subject_link_id == link.id,
        )
    )
    for module_id in (seed.module.id, module_b.id):
        await db_session.execute(
            models.class_subject_module.insert().values(
                organization_id=seed.organization.id,
                class_subject_link_id=link.id,
                module_id=module_id,
            )
        )
    await sync_curricular_projection(db_session, seed.organization.id, seed.year)
    await db_session.commit()

    bundle = await _class_snapshot(db_session, seed)
    check = aggregate_capacity_check(bundle.snapshot, bundle.periods)
    # 50 (module A) + 100 (module B) requested against the 50-minute period
    # that starts after MOMENT: residual demand follows the selection.
    assert check.class_deficits == {seed.class_.id: 100}, (check.deficits, check.class_deficits)

    await db_session.execute(
        delete(models.class_subject_module).where(
            models.class_subject_module.c.organization_id == seed.organization.id,
            models.class_subject_module.c.class_subject_link_id == link.id,
            models.class_subject_module.c.module_id == module_b.id,
        )
    )
    await sync_curricular_projection(db_session, seed.organization.id, seed.year)
    await db_session.commit()

    bundle = await _class_snapshot(db_session, seed)
    assert aggregate_capacity_check(bundle.snapshot, bundle.periods).class_deficits == {}
