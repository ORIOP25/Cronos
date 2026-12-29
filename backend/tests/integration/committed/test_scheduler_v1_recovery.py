from dataclasses import dataclass
from datetime import UTC, date, datetime, time

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError

from app import models
from app.scheduler.application.publishing import ProposalPayload
from app.scheduler.composition import generate_schedule
from app.scheduler.domain.candidate import SchedulingStrategy, UnavailableResource
from app.scheduler.domain.debt import DebtOrigin
from app.scheduler.domain.demand import ExecutionEntry, ModuleCredit
from app.scheduler.infrastructure.jobs import claim_next_job, enqueue_generation
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularDebtRevision,
    CurricularRequirement,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
    SchedulerProposalV1,
    SchedulerRecoveryReservationV1,
)
from app.scheduler.infrastructure.progress import (
    record_debt,
    record_execution,
    revise_debt,
)
from app.scheduler.infrastructure.proposals import persist_proposal
from app.scheduler.infrastructure.snapshot import load_snapshot
from tests._support.db_fixtures import create_teacher_profile
from tests._support.scheduler_v1 import (
    MOMENT,
    add_lesson,
    add_version,
    lesson_interval,
    seed_generatable_school,
    seed_published_baseline,
    seed_v1_assignment,
)

pytestmark = pytest.mark.postgresql

TIMESTAMP = datetime(2026, 9, 23, 12, tzinfo=UTC)
LESSON_DATE = date(2026, 9, 23)


async def _seed_with_debt(db_session, suffix: str, *, debt_minutes: int = 50):
    seed = await seed_v1_assignment(
        db_session,
        clerk_user_id=f"w02_rec_{suffix}",
        clerk_org_id=f"w02_rec_org_{suffix}",
    )
    version = await add_version(db_session, seed, status="CANDIDATE")
    start, end = lesson_interval(LESSON_DATE, 9)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="lesson:1",
        school_date=LESSON_DATE,
        start=start,
        end=end,
    )
    debt_id = await record_debt(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        DebtOrigin(
            f"occurrence:{suffix}",
            1,
            date(2026, 9, 22),
            debt_minutes,
            seed.membership.id,
            "Missed lesson",
            TIMESTAMP,
        ),
    )
    return seed, version, lesson, debt_id


@pytest.mark.asyncio
async def test_record_execution_releases_reserved_debt(db_session):
    seed, version, lesson, debt_id = await _seed_with_debt(db_session, "b")
    version.status = "ACTIVE"
    version.approved_at = TIMESTAMP
    await db_session.flush()
    db_session.add(
        SchedulerRecoveryReservationV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            version_id=version.id,
            assignment_id=seed.assignment.id,
            lesson_id=lesson.id,
            debt_id=debt_id,
            minutes=50,
        )
    )
    await db_session.flush()

    await record_execution(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        ExecutionEntry(
            "manual:1",
            1,
            seed.membership.id,
            "Recovered lesson",
            (ModuleCredit(seed.module.id, 50),),
            recorded_at=TIMESTAMP,
        ),
        planning_relevant=True,
    )

    reservations = (await db_session.scalars(select(SchedulerRecoveryReservationV1))).all()
    assert reservations == []


@pytest.mark.asyncio
async def test_revise_debt_appends_audited_revision_and_rejects_negative_open(db_session):
    seed, _, _, debt_id = await _seed_with_debt(db_session, "d")

    revision_id = await revise_debt(
        db_session,
        seed.organization.id,
        seed.year.id,
        debt_id,
        origin="manual:1",
        revision=1,
        delta_minutes=10,
        author_id=seed.membership.id,
        reason="Add missed minutes",
        recorded_at=TIMESTAMP,
    )
    replay_id = await revise_debt(
        db_session,
        seed.organization.id,
        seed.year.id,
        debt_id,
        origin="manual:1",
        revision=1,
        delta_minutes=10,
        author_id=seed.membership.id,
        reason="Add missed minutes",
        recorded_at=TIMESTAMP,
    )

    revisions = (await db_session.scalars(select(CurricularDebtRevision))).all()
    assert revision_id == replay_id
    assert [(row.delta_minutes, row.revision) for row in revisions] == [(10, 1)]

    with pytest.raises(ValueError, match="Conflicting replay"):
        await revise_debt(
            db_session,
            seed.organization.id,
            seed.year.id,
            debt_id,
            origin="manual:1",
            revision=1,
            delta_minutes=20,
            author_id=seed.membership.id,
            reason="Different",
            recorded_at=TIMESTAMP,
        )


@pytest.mark.asyncio
async def test_reservation_cannot_mix_assignments_or_debts(db_session):
    seed, version, lesson, _ = await _seed_with_debt(db_session, "e")
    second_class = models.Class(
        name="B",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=seed.course.id,
        organization_id=seed.organization.id,
    )
    module_b = models.Module(
        organization_id=seed.organization.id,
        subject_id=seed.subject.id,
        name="Module B",
        required_minutes=50,
        order=2,
    )
    db_session.add_all((second_class, module_b))
    await db_session.flush()
    teacher_b = await create_teacher_profile(db_session, organization_id=seed.organization.id)
    assignment_b = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=second_class.id,
        subject_id=seed.subject.id,
        teacher_id=teacher_b.id,
    )
    db_session.add(assignment_b)
    await db_session.flush()
    db_session.add(
        CurricularRequirement(
            organization_id=seed.organization.id,
            assignment_id=assignment_b.id,
            module_id=module_b.id,
            sequence=1,
            required_minutes=50,
        )
    )
    await db_session.flush()
    debt_b_id = await record_debt(
        db_session,
        seed.organization.id,
        seed.year.id,
        assignment_b.id,
        DebtOrigin(
            "occurrence:other",
            1,
            date(2026, 9, 22),
            50,
            seed.membership.id,
            "Other class",
            TIMESTAMP,
        ),
    )

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                SchedulerRecoveryReservationV1(
                    organization_id=seed.organization.id,
                    school_year_id=seed.year.id,
                    version_id=version.id,
                    assignment_id=seed.assignment.id,
                    lesson_id=lesson.id,
                    debt_id=debt_b_id,
                    minutes=10,
                )
            )
            await db_session.flush()


@pytest.mark.asyncio
async def test_physical_minutes_must_match_the_interval(db_session):
    seed = await seed_v1_assignment(
        db_session, clerk_user_id="w02_rec_f", clerk_org_id="w02_rec_org_f"
    )
    version = await add_version(db_session, seed, status="CANDIDATE")
    start, end = lesson_interval(LESSON_DATE, 9)

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                SchedulerLessonV1(
                    organization_id=seed.organization.id,
                    school_year_id=seed.year.id,
                    version_id=version.id,
                    assignment_id=seed.assignment.id,
                    teacher_id=seed.assignment.teacher_id,
                    stable_key="lesson:bad",
                    school_date=LESSON_DATE,
                    starts_at=start,
                    ends_at=end,
                    room_id=seed.room.id,
                    physical_minutes=61,
                    credit_minutes=60,
                )
            )
            await db_session.flush()


@dataclass(frozen=True)
class _SnapshotFixture:
    organization_id: int
    school_year_id: int
    membership_id: int
    version_id: int
    class_id: int
    substitute_teacher_id: int
    block_ids: tuple[int, ...]
    reservation_ids: tuple[int, ...]
    slice_ids: tuple[int, ...]
    availability_ids: tuple[int, ...]
    lunch_ids: tuple[int, ...]
    meeting_ids: tuple[int, ...]
    event_ids: tuple[int, ...]


async def _snapshot_fixture(db_session, suffix: str) -> _SnapshotFixture:
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id=f"w25_fixture_{suffix}",
        clerk_org_id=f"w25_fixture_org_{suffix}",
        module_minutes=2500,
    )
    await db_session.commit()
    version = await seed_published_baseline(db_session, seed, now_utc=MOMENT)
    organization_id = seed.organization.id
    substitute = await create_teacher_profile(
        db_session, organization_id=organization_id, name="Substituto W25"
    )
    substitute_subject = models.Subject(
        name="Matemática",
        organization_id=organization_id,
        room_type_id=seed.subject.room_type_id,
    )
    db_session.add(substitute_subject)
    await db_session.flush()
    substitute_module = models.Module(
        organization_id=organization_id,
        subject_id=substitute_subject.id,
        name="Módulo Substituto",
        required_minutes=100,
        order=1,
    )
    substitute_assignment = CurricularAssignment(
        organization_id=organization_id,
        school_year_id=seed.year.id,
        class_id=seed.class_.id,
        subject_id=substitute_subject.id,
        teacher_id=substitute.id,
    )
    substitute_link = models.ClassSubjectLink(
        organization_id=organization_id,
        class_id=seed.class_.id,
        subject_id=substitute_subject.id,
        grade_level=seed.class_.grade_level,
        teacher_id=substitute.id,
    )
    db_session.add_all((substitute_module, substitute_assignment, substitute_link))
    await db_session.flush()
    db_session.add(
        CurricularRequirement(
            organization_id=organization_id,
            assignment_id=substitute_assignment.id,
            module_id=substitute_module.id,
            sequence=1,
            required_minutes=100,
        )
    )
    await db_session.execute(
        models.class_subject_module.insert().values(
            organization_id=organization_id,
            class_subject_link_id=substitute_link.id,
            module_id=substitute_module.id,
        )
    )
    lessons = list(
        (
            await db_session.scalars(
                select(SchedulerLessonV1)
                .where(
                    SchedulerLessonV1.organization_id == organization_id,
                    SchedulerLessonV1.version_id == version.id,
                )
                .order_by(SchedulerLessonV1.starts_at, SchedulerLessonV1.id)
            )
        ).all()
    )
    assert len(lessons) >= 24, "The fixture needs enough upcoming lessons."
    timeslots = list(
        (
            await db_session.scalars(
                select(models.Timeslot).where(models.Timeslot.organization_id == organization_id)
            )
        ).all()
    )
    slot_by_day = {row.day_of_week: row for row in timeslots}
    block_ids: list[int] = []
    for lesson in lessons[4:24]:
        log = SchedulerLessonLogV1(
            organization_id=organization_id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            status="OCCURRENCE",
            decision="SUBSTITUTED",
            decided_at=MOMENT,
            decided_by_membership_id=seed.membership.id,
            logged_by_membership_id=seed.membership.id,
            logged_at=MOMENT,
            created_at=MOMENT,
            updated_at=MOMENT,
        )
        db_session.add(log)
        await db_session.flush()
        block = models.OperationalScheduleBlock(
            organization_id=organization_id,
            source_occurrence_revision=1,
            origin_kind=models.OperationalBlockOrigin.V1,
            source_v1_lesson_log_id=log.id,
            substitute_curricular_assignment_id=substitute_assignment.id,
            date=lesson.school_date,
            timeslot_id=slot_by_day[lesson.school_date.weekday()].id,
            room_id=lesson.room_id,
            class_id=seed.class_.id,
            teacher_id=substitute.id,
            subject_id=substitute_subject.id,
            module_id=substitute_module.id,
            status=models.OperationalBlockStatus.ACTIVE,
            execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
            created_by_membership_id=seed.membership.id,
            created_at=MOMENT,
        )
        db_session.add(block)
        await db_session.flush()
        block_ids.append(block.id)

    reservation_ids: list[int] = []
    for index, lesson in enumerate(lessons[1:3]):
        debt_id = await record_debt(
            db_session,
            organization_id,
            seed.year.id,
            seed.assignment.id,
            DebtOrigin(
                f"w25:occurrence:{suffix}:{index}",
                1,
                lesson.school_date,
                lesson.credit_minutes,
                seed.membership.id,
                "Missed lesson for W25",
                MOMENT,
            ),
        )
        reservation = SchedulerRecoveryReservationV1(
            organization_id=organization_id,
            school_year_id=seed.year.id,
            version_id=version.id,
            assignment_id=seed.assignment.id,
            lesson_id=lesson.id,
            debt_id=debt_id,
            minutes=lesson.credit_minutes,
        )
        db_session.add(reservation)
        await db_session.flush()
        reservation_ids.append(reservation.id)

    original_teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    original_teacher.availability_submitted = True
    substitute.availability_submitted = True
    seed.class_.availability_submitted = True
    availability_rows = [
        models.Availability(
            organization_id=organization_id,
            teacher_id=teacher_id,
            timeslot_id=slot.id,
            score=2,
            week=1,
        )
        for teacher_id in (original_teacher.id, substitute.id)
        for slot in timeslots
    ]
    db_session.add_all(availability_rows)
    db_session.add_all(
        models.ClassAvailability(
            organization_id=organization_id,
            class_id=seed.class_.id,
            timeslot_id=slot.id,
            score=2,
        )
        for slot in timeslots
    )
    db_session.add(
        models.OrganizationGridSettings(
            organization_id=organization_id,
            lunch_window_start=time(12, 0),
            lunch_window_end=time(13, 0),
            lunch_min_duration_minutes=30,
        )
    )
    lunch_rows = [
        models.TeacherLunchPreference(
            organization_id=organization_id,
            teacher_id=teacher_id,
            weekday=1,
            week=1,
            start_time=time(12, 0),
        )
        for teacher_id in (original_teacher.id, substitute.id)
    ]
    db_session.add_all(lunch_rows)
    meetings = [
        models.SchoolMeeting(
            organization_id=organization_id,
            title=f"Reunião W25 {index}",
            date=day,
            start_time=time(10, 0),
            end_time=time(11, 0),
            participant_mode="ALL",
        )
        for index, day in enumerate((date(2027, 5, 5), date(2027, 5, 12)), start=1)
    ]
    db_session.add_all(meetings)
    events = [
        models.SchoolCalendarEvent(
            organization_id=organization_id,
            school_year_start_year=seed.year.start_date.year,
            name=f"Feriado W25 {index}",
            start_date=day,
            end_date=day,
            event_type=models.CalendarEventType.national_holiday,
            source=models.CalendarEventSource.manual,
        )
        for index, day in enumerate((date(2027, 6, 7), date(2027, 6, 8)), start=1)
    ]
    db_session.add_all(events)
    await db_session.flush()
    slice_ids = list(
        (
            await db_session.scalars(
                select(SchedulerLessonSliceV1.id)
                .where(SchedulerLessonSliceV1.organization_id == organization_id)
                .order_by(SchedulerLessonSliceV1.id)
            )
        ).all()
    )
    await db_session.commit()
    return _SnapshotFixture(
        organization_id=organization_id,
        school_year_id=seed.year.id,
        membership_id=seed.membership.id,
        version_id=version.id,
        class_id=seed.class_.id,
        substitute_teacher_id=substitute.id,
        block_ids=tuple(block_ids),
        reservation_ids=tuple(reservation_ids),
        slice_ids=tuple(slice_ids),
        availability_ids=tuple(row.id for row in availability_rows),
        lunch_ids=tuple(row.id for row in lunch_rows),
        meeting_ids=tuple(row.id for row in meetings),
        event_ids=tuple(row.id for row in events),
    )


async def _reverse_physical_rows(db_session, model, ids) -> None:
    """Rewrite the physical heap order to the reverse of the id order.

    A plain update is HOT and keeps its line pointer. Moving the primary key away
    and restoring it in the wanted order gives every final tuple a new position.
    """
    ordered = sorted(ids)
    if len(ordered) < 2:
        return
    offset = 1_000_000
    for row_id in ordered:
        await db_session.execute(
            update(model)
            .where(model.id == row_id)
            .values(id=row_id + offset)
            .execution_options(synchronize_session=False)
        )
    for row_id in reversed(ordered):
        await db_session.execute(
            update(model)
            .where(model.id == row_id + offset)
            .values(id=row_id)
            .execution_options(synchronize_session=False)
        )
    await db_session.flush()
    rows = (
        await db_session.execute(text(f"SELECT id FROM {model.__tablename__} ORDER BY ctid"))
    ).all()
    assert [int(row[0]) for row in rows] == list(reversed(ordered))


async def _reverse_snapshot_rows(db_session, fixture: _SnapshotFixture) -> None:
    for model, ids in (
        (models.OperationalScheduleBlock, fixture.block_ids),
        (SchedulerRecoveryReservationV1, fixture.reservation_ids),
        (SchedulerLessonSliceV1, fixture.slice_ids),
        (models.Availability, fixture.availability_ids),
        (models.TeacherLunchPreference, fixture.lunch_ids),
        (models.SchoolMeeting, fixture.meeting_ids),
        (models.SchoolCalendarEvent, fixture.event_ids),
    ):
        await _reverse_physical_rows(db_session, model, ids)


async def _load_recovery_snapshot(db_session, fixture: _SnapshotFixture):
    return await load_snapshot(
        db_session,
        fixture.organization_id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=MOMENT,
        school_year_id=fixture.school_year_id,
    )


@pytest.mark.asyncio
async def test_w25_snapshot_digest_ignores_physical_row_order(db_session):
    fixture = await _snapshot_fixture(db_session, "order")
    before = await _load_recovery_snapshot(db_session, fixture)
    assert len(fixture.block_ids) == 20
    assert len(fixture.reservation_ids) == 2
    assert len(before.snapshot.reservations) == 2
    assert (
        len(
            [
                row
                for row in before.snapshot.unavailable
                if row.resource_type is UnavailableResource.CLASS
                and row.resource_id == fixture.class_id
            ]
        )
        >= 20
    )

    await _reverse_snapshot_rows(db_session, fixture)
    after = await _load_recovery_snapshot(db_session, fixture)

    assert after.digest == before.digest


@pytest.mark.asyncio
async def test_f6_r59_generation_is_saved_after_rows_move_between_queue_and_save(db_session):
    fixture = await _snapshot_fixture(db_session, "r59")
    queued = await enqueue_generation(
        db_session,
        fixture.organization_id,
        idempotency_key="f6-r59",
        requested_by_membership_id=fixture.membership_id,
        now_utc=MOMENT,
    )
    assert len(queued.digest) == 64

    await _reverse_snapshot_rows(db_session, fixture)
    fresh = await _load_recovery_snapshot(db_session, fixture)
    assert fresh.digest == queued.digest

    claim = await claim_next_job(db_session, now_utc=MOMENT)
    assert claim is not None
    generation = generate_schedule(
        fresh.snapshot,
        fresh.periods,
        assess_recovery=False,
        time_limit_seconds=30.0,
        num_workers=1,
        random_seed=1,
        stop_at_first_complete=True,
    )
    assert generation.outcome == "COMPLETE", generation.message
    assert generation.candidate is not None

    outcome = await persist_proposal(
        db_session,
        organization_id=fixture.organization_id,
        job_id=queued.job.id,
        attempt_token=claim.attempt_token,
        bundle=fresh,
        candidate=generation.candidate,
        payload=ProposalPayload(metrics={"stop_reason": "TEST"}, diff={}),
        policy_version="v1-uncalibrated",
        now_utc=MOMENT,
    )
    assert outcome.refused is None
    assert outcome.proposal_id is not None
    proposal = await db_session.scalar(
        select(SchedulerProposalV1).where(SchedulerProposalV1.id == outcome.proposal_id)
    )
    assert proposal is not None
    assert proposal.status == "PENDING"
