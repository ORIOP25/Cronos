"""Phase 3 S19: stored lessons keep the grid building of their room on every read.

Covers approval of multi-building proposals, the next generation baseline,
moving a class or room between generation and approval (F3-R18) and the
single-building legacy digest (F3-I08).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app import models
from app.scheduler.domain.candidate import (
    CandidateSchedule,
    SchedulingStrategy,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import (
    ValidationViolationCode,
    validate_candidate,
)
from app.scheduler.domain.serialization import period_to_dict
from app.scheduler.infrastructure.jobs import enqueue_generation
from app.scheduler.infrastructure.models import (
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerProposalV1,
    SchedulerVersionV1,
)
from app.scheduler.infrastructure.proposals import ProposalConflict, approve_proposal
from app.scheduler.infrastructure.snapshot import load_snapshot, load_version_lessons
from tests._support.db_fixtures import create_teacher_profile
from tests._support.scheduler_v1 import (
    MOMENT,
    add_class_sharing_subject,
    add_lesson,
    add_version,
    run_job,
    seed_generatable_school,
    seed_joint_school,
)

pytestmark = pytest.mark.postgresql

LISBON = ZoneInfo("Europe/Lisbon")


async def _first_building(db_session, organization_id: int) -> models.SchoolBuilding:
    building = await db_session.scalar(
        select(models.SchoolBuilding)
        .where(models.SchoolBuilding.organization_id == organization_id)
        .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
        .limit(1)
    )
    assert building is not None
    return building


async def _add_building(
    db_session,
    organization_id: int,
    *,
    name: str,
    code: str,
    sort_order: int = 1,
    has_own_grid: bool = True,
) -> models.SchoolBuilding:
    building = models.SchoolBuilding(
        organization_id=organization_id,
        name=name,
        code=code,
        has_own_grid=has_own_grid,
        sort_order=sort_order,
    )
    db_session.add(building)
    await db_session.flush()
    return building


async def _active_grid(
    db_session,
    organization_id: int,
    building_id: int,
    slots: list[tuple[int, time, time]],
) -> models.GridVersion:
    version = models.GridVersion(
        organization_id=organization_id,
        building_id=building_id,
        effective_date=date(2026, 9, 1),
        state=models.GridVersionState.ACTIVE,
    )
    db_session.add(version)
    await db_session.flush()
    db_session.add_all(
        models.Timeslot(
            organization_id=organization_id,
            grid_version_id=version.id,
            day_of_week=weekday,
            start_time=start,
            end_time=end,
        )
        for weekday, start, end in slots
    )
    await db_session.flush()
    return version


async def _two_building_school(
    db_session,
    *,
    prefix: str,
    module_minutes: int = 50,
    second_class: bool = True,
):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id=f"{prefix}-admin",
        clerk_org_id=f"{prefix}-org",
        module_minutes=module_minutes,
    )
    polo = await _first_building(db_session, seed.organization.id)
    sede = await _add_building(db_session, seed.organization.id, name="Sede", code="SD")
    await _active_grid(db_session, seed.organization.id, polo.id, [(0, time(9, 0), time(9, 50))])
    await _active_grid(db_session, seed.organization.id, sede.id, [(0, time(10, 30), time(11, 20))])
    seed.class_.building_id = polo.id
    seed.room.building_id = polo.id
    room_sede = models.Room(
        organization_id=seed.organization.id,
        name="Sala Sede",
        capacity=25,
        room_type_id=seed.room.room_type_id,
        building_id=sede.id,
    )
    db_session.add(room_sede)
    second = None
    if second_class:
        second, _assignment, _link = await add_class_sharing_subject(
            db_session, seed, name="B", module_minutes=module_minutes
        )
        second.building_id = sede.id
    await db_session.commit()
    return seed, polo, sede, room_sede, second


async def _pending_proposal(db_session, organization_id: int) -> SchedulerProposalV1:
    proposal = await db_session.scalar(
        select(SchedulerProposalV1)
        .where(
            SchedulerProposalV1.organization_id == organization_id,
            SchedulerProposalV1.status == "PENDING",
        )
        .order_by(SchedulerProposalV1.id.desc())
        .limit(1)
    )
    assert proposal is not None
    return proposal


async def _approve(db_session, seed, proposal_id: int, *, now: datetime = MOMENT):
    return await approve_proposal(
        db_session,
        organization_id=seed.organization.id,
        proposal_id=proposal_id,
        decided_by_membership_id=seed.membership.id,
        now_utc=now,
    )


async def test_two_building_generation_approves_and_next_baseline_keeps_unchanged_diff(
    db_session, monkeypatch
):
    seed, polo, sede, room_sede, second = await _two_building_school(db_session, prefix="s19-two")
    assert second is not None
    await run_job(db_session, monkeypatch, seed, key="two-first", now=MOMENT)
    first = await _pending_proposal(db_session, seed.organization.id)
    first_version = await db_session.get(SchedulerVersionV1, first.version_id)
    assert first_version is not None

    stored = await load_version_lessons(
        db_session,
        seed.organization.id,
        seed.year.id,
        first_version,
        LISBON,
    )
    assert {
        lesson.period.building_id for lesson in stored.lessons if lesson.room_id == room_sede.id
    } == {sede.id}
    assert {
        lesson.period.building_id for lesson in stored.lessons if lesson.room_id == seed.room.id
    } == {polo.id}

    approval = await _approve(db_session, seed, first.id)
    active = await db_session.get(SchedulerVersionV1, approval.active_version_id)
    await db_session.refresh(active)
    assert active.status == "ACTIVE"
    await db_session.refresh(first)
    assert first.status == "APPROVED"
    state = await db_session.get(models.SchedulerSchoolYearState, seed.state.id)
    await db_session.refresh(state)
    assert state.school_year_publication_state is models.SchoolYearPublicationState.PUBLISHED

    baseline = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )
    assert baseline.snapshot.baseline_lessons
    assert {lesson.period.building_id for lesson in baseline.snapshot.baseline_lessons} == {
        polo.id,
        sede.id,
    }

    seed.state.planning_revision += 1
    await db_session.commit()
    await run_job(db_session, monkeypatch, seed, key="two-second", now=MOMENT)
    second_proposal = await _pending_proposal(db_session, seed.organization.id)
    assert second_proposal.diff_json is not None
    diff = second_proposal.diff_json
    assert diff["is_first_generation"] is False
    assert diff["physical"] == []
    assert diff["modular"] == []
    assert diff["counts"] == {
        "added": 0,
        "removed": 0,
        "moved": 0,
        "room_changed": 0,
        "modular_updates": 0,
        "group_changes": 0,
    }

    second_approval = await _approve(db_session, seed, second_proposal.id)
    second_active = await db_session.get(SchedulerVersionV1, second_approval.active_version_id)
    await db_session.refresh(second_active)
    assert second_active.status == "ACTIVE"
    await db_session.refresh(second_proposal)
    assert second_proposal.status == "APPROVED"


async def test_venue_without_grid_keeps_the_grid_of_the_class_building(db_session, monkeypatch):
    seed, _polo, sede, _room_sede, _second = await _two_building_school(
        db_session, prefix="s19-venue", second_class=False
    )
    venue = await _add_building(
        db_session,
        seed.organization.id,
        name="Pavilhao",
        code="PV",
        sort_order=2,
        has_own_grid=False,
    )
    seed.class_.building_id = sede.id
    seed.room.building_id = venue.id
    db_session.add(
        models.ClassBuildingDay(
            organization_id=seed.organization.id,
            class_id=seed.class_.id,
            weekday=0,
            building_id=venue.id,
        )
    )
    await db_session.commit()
    await run_job(db_session, monkeypatch, seed, key="venue", now=MOMENT)
    proposal = await _pending_proposal(db_session, seed.organization.id)
    version = await db_session.get(SchedulerVersionV1, proposal.version_id)

    stored = await load_version_lessons(
        db_session, seed.organization.id, seed.year.id, version, LISBON
    )
    assert [(lesson.room_id, lesson.period.building_id) for lesson in stored.lessons] == [
        (seed.room.id, sede.id)
    ]

    await _approve(db_session, seed, proposal.id)
    await db_session.refresh(proposal)
    assert proposal.status == "APPROVED"


@pytest.mark.parametrize("moved", ["class", "room"])
async def test_move_between_generation_and_approval_is_refused(db_session, monkeypatch, moved):
    seed, polo, sede, _room_sede, _second = await _two_building_school(
        db_session,
        prefix=f"s19-move-{moved}",
        second_class=False,
    )
    await run_job(db_session, monkeypatch, seed, key=f"move-{moved}", now=MOMENT)
    proposal = await _pending_proposal(db_session, seed.organization.id)
    version = await db_session.get(SchedulerVersionV1, proposal.version_id)
    assert version is not None

    stored = await load_version_lessons(
        db_session, seed.organization.id, seed.year.id, version, LISBON
    )
    assert [lesson.period.building_id for lesson in stored.lessons] == [polo.id]

    if moved == "class":
        seed.class_.building_id = sede.id
    else:
        seed.room.building_id = sede.id
    await db_session.commit()

    with pytest.raises(ProposalConflict) as error:
        await _approve(db_session, seed, proposal.id)
    assert error.value.code == "proposal_stale"
    assert "NOT_IN_GRID" in error.value.context.get("violations", [])
    await db_session.refresh(proposal)
    assert proposal.status == "STALE"
    assert proposal.reason == "VALIDATION_FAILED"


@pytest.mark.parametrize("moved", ["class", "class_and_room"])
async def test_past_lesson_in_old_building_does_not_block_next_generation(
    db_session, monkeypatch, moved
):
    seed, polo, sede, _room_sede, _second = await _two_building_school(
        db_session,
        prefix=f"s19-past-{moved}",
        module_minutes=100,
        second_class=False,
    )
    version = await add_version(db_session, seed, status="ACTIVE", approved_at=MOMENT)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="101",
        school_date=date(2026, 9, 7),
        start=datetime(2026, 9, 7, 8, 0, tzinfo=UTC),
        end=datetime(2026, 9, 7, 8, 50, tzinfo=UTC),
        credit_minutes=50,
        room_id=seed.room.id,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            module_id=seed.module.id,
            offset_minutes=0,
            minutes=50,
        )
    )
    seed.class_.building_id = sede.id
    if moved == "class_and_room":
        seed.room.building_id = sede.id
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    seed.state.lock_version += 1
    seed.organization.first_real_schedule_approved_at = MOMENT
    await db_session.commit()

    now = datetime(2026, 9, 10, 7, 0, tzinfo=UTC)
    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=now,
        school_year_id=seed.year.id,
    )
    snapshot = bundle.snapshot
    assert len(snapshot.protected_lessons) == 1
    stored_building = sede if moved == "class_and_room" else polo
    assert snapshot.protected_lessons[0].period.building_id == stored_building.id
    report = validate_candidate(snapshot, CandidateSchedule(snapshot.protected_lessons))
    assert ValidationViolationCode.NOT_IN_GRID not in {
        violation.code for violation in report.violations
    }
    assert ValidationViolationCode.INELIGIBLE_ROOM not in {
        violation.code for violation in report.violations
    }

    await run_job(db_session, monkeypatch, seed, key=f"past-{moved}", now=now)
    proposal = await _pending_proposal(db_session, seed.organization.id)
    approval = await _approve(db_session, seed, proposal.id, now=now)
    active = await db_session.get(SchedulerVersionV1, approval.active_version_id)
    await db_session.refresh(active)
    assert active.status == "ACTIVE"


async def test_future_history_keeps_its_resources_busy_in_every_building(db_session):
    seed, _polo, _sede, _room_sede, _second = await _two_building_school(
        db_session, prefix="s19-history", module_minutes=100, second_class=False
    )
    version = await add_version(db_session, seed, status="ACTIVE", approved_at=MOMENT)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="101",
        school_date=date(2026, 9, 7),
        start=datetime(2026, 9, 7, 8, 0, tzinfo=UTC),
        end=datetime(2026, 9, 7, 8, 50, tzinfo=UTC),
        credit_minutes=50,
        room_id=seed.room.id,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            module_id=seed.module.id,
            offset_minutes=0,
            minutes=50,
        )
    )
    # Logged while it still runs: history whose interval is not over yet.
    now = datetime(2026, 9, 7, 8, 10, tzinfo=UTC)
    db_session.add(
        SchedulerLessonLogV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            status="OCCURRENCE",
            revision=1,
            logged_by_membership_id=seed.membership.id,
            logged_at=now,
            created_at=now,
            updated_at=now,
        )
    )
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    seed.organization.first_real_schedule_approved_at = MOMENT
    await db_session.commit()

    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=now,
        school_year_id=seed.year.id,
    )
    assert {row.resource_type: row.period.building_id for row in bundle.snapshot.unavailable} == {
        UnavailableResource.CLASS: None,
        UnavailableResource.ROOM: None,
        UnavailableResource.TEACHER: None,
    }


async def test_joint_lesson_is_approved_with_the_grid_of_its_rooms(db_session, monkeypatch):
    joint = await seed_joint_school(db_session, module_minutes=50)
    seed = joint.base
    polo = await _first_building(db_session, seed.organization.id)
    sede = await _add_building(db_session, seed.organization.id, name="Sede", code="SD")
    await _active_grid(db_session, seed.organization.id, polo.id, [(0, time(9, 0), time(9, 50))])
    await _active_grid(db_session, seed.organization.id, sede.id, [(0, time(10, 30), time(11, 20))])
    seed.class_.building_id = sede.id
    joint.second_class.building_id = sede.id
    rooms = await db_session.scalars(
        select(models.Room).where(models.Room.organization_id == seed.organization.id)
    )
    for room in rooms:
        room.building_id = sede.id
    await db_session.commit()

    await run_job(db_session, monkeypatch, seed, key="joint", now=MOMENT)
    proposal = await _pending_proposal(db_session, seed.organization.id)
    version = await db_session.get(SchedulerVersionV1, proposal.version_id)
    stored = await load_version_lessons(
        db_session, seed.organization.id, seed.year.id, version, LISBON
    )
    assert [lesson.period.building_id for lesson in stored.lessons] == [sede.id]

    await _approve(db_session, seed, proposal.id)
    await db_session.refresh(proposal)
    assert proposal.status == "APPROVED"


async def test_single_building_stored_lessons_stay_untagged_and_keep_digest(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s19-single-admin",
        clerk_org_id="s19-single-org",
        module_minutes=100,
        preferred_end_date=date(2026, 12, 31),
    )
    version = await add_version(db_session, seed, status="ACTIVE", approved_at=MOMENT)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="101",
        school_date=date(2026, 9, 7),
        start=datetime(2026, 9, 7, 8, 0, tzinfo=UTC),
        end=datetime(2026, 9, 7, 8, 50, tzinfo=UTC),
        credit_minutes=50,
        room_id=seed.room.id,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            module_id=seed.module.id,
            offset_minutes=0,
            minutes=50,
        )
    )
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    await db_session.commit()

    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )
    stored = bundle.snapshot.protected_lessons + bundle.snapshot.baseline_lessons
    assert stored
    # The digest serializes the period: an untagged one keeps the legacy four tokens.
    assert all(len(period_to_dict(lesson.period)) == 4 for lesson in stored)


async def test_marks_in_one_building_generate_and_approve_with_different_hours(
    db_session, monkeypatch
):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s19-marks-admin",
        clerk_org_id="s19-marks-org",
        module_minutes=50,
    )
    organization_id = seed.organization.id
    polo = await _first_building(db_session, organization_id)
    sede = await _add_building(db_session, organization_id, name="Sede", code="SD")
    hours = {polo.id: (time(9, 0), time(9, 50)), sede.id: (time(8, 30), time(9, 20))}
    for building_id, (start, end) in hours.items():
        await _active_grid(
            db_session, organization_id, building_id, [(0, start, end), (1, start, end)]
        )
    seed.class_.building_id = polo.id
    seed.room.building_id = polo.id
    db_session.add(
        models.Room(
            organization_id=organization_id,
            name="Sala Sede",
            capacity=25,
            room_type_id=seed.room.room_type_id,
            building_id=sede.id,
        )
    )
    # One teacher marks only the Polo, one only the Sede and one both.
    marked = [(seed.assignment.teacher_id, (polo.id,))]
    classes = [(seed.class_, seed.assignment, (polo.id,))]
    for name, building, teaches_in in (
        ("B", sede, (sede.id,)),
        ("C", polo, (polo.id, sede.id)),
    ):
        class_, assignment, link = await add_class_sharing_subject(
            db_session, seed, name=name, module_minutes=50
        )
        class_.building_id = building.id
        teacher = await create_teacher_profile(db_session, organization_id=organization_id)
        assignment.teacher_id = link.teacher_id = teacher.id
        marked.append((teacher.id, teaches_in))
        classes.append((class_, assignment, teaches_in))
    for teacher_id, building_ids in marked:
        teacher = await db_session.get(models.Teacher, teacher_id)
        teacher.availability_submitted = True
        slot_ids = await db_session.scalars(
            select(models.Timeslot.id)
            .join(models.GridVersion, models.GridVersion.id == models.Timeslot.grid_version_id)
            .where(
                models.Timeslot.organization_id == organization_id,
                models.GridVersion.building_id.in_(building_ids),
            )
        )
        db_session.add_all(
            models.Availability(
                organization_id=organization_id,
                teacher_id=teacher_id,
                timeslot_id=slot_id,
                score=2,
            )
            for slot_id in slot_ids
        )
    await db_session.commit()

    await run_job(db_session, monkeypatch, seed, key="marks", now=MOMENT)
    proposal = await _pending_proposal(db_session, organization_id)
    await _approve(db_session, seed, proposal.id)
    await db_session.refresh(proposal)
    assert proposal.status == "APPROVED"

    bundle = await load_snapshot(
        db_session,
        organization_id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )
    lessons = bundle.snapshot.baseline_lessons
    assert sorted(
        (bundle.snapshot.assignment_for(row.assignment_id).teacher_id, row.credit_minutes)
        for row in lessons
    ) == sorted((teacher_id, 50) for teacher_id, _buildings in marked)
    report = validate_candidate(bundle.snapshot, CandidateSchedule(lessons))
    assert ValidationViolationCode.RESOURCE_UNAVAILABLE not in {
        violation.code for violation in report.violations
    }


async def test_presence_of_marks_in_one_building_is_accepted_for_generation(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s19-presence-admin",
        clerk_org_id="s19-presence-org",
        module_minutes=120,
    )
    organization_id = seed.organization.id
    polo = await _first_building(db_session, organization_id)
    sede = await _add_building(db_session, organization_id, name="Sede", code="SD")
    await _active_grid(
        db_session,
        organization_id,
        polo.id,
        [(0, time(hour), time(hour + 1)) for hour in (9, 10, 11)],
    )
    await _active_grid(
        db_session,
        organization_id,
        sede.id,
        [(0, time(hour, 30), time(hour + 1, 30)) for hour in (8, 9, 10)],
    )
    seed.class_.building_id = polo.id
    seed.room.building_id = polo.id
    teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    teacher.availability_submitted = True
    teacher.minimum_presence_hours = 2
    teacher.maximum_presence_gap_hours = 0
    slot_ids = await db_session.scalars(
        select(models.Timeslot.id)
        .join(models.GridVersion, models.GridVersion.id == models.Timeslot.grid_version_id)
        .where(
            models.Timeslot.organization_id == organization_id,
            models.GridVersion.building_id == polo.id,
        )
    )
    db_session.add_all(
        models.Availability(
            organization_id=organization_id, teacher_id=teacher.id, timeslot_id=slot_id, score=2
        )
        for slot_id in slot_ids
    )
    await db_session.commit()

    job = await enqueue_generation(
        db_session,
        organization_id,
        idempotency_key="presence",
        requested_by_membership_id=seed.membership.id,
        now_utc=MOMENT,
    )

    assert job.job.status == "QUEUED"
