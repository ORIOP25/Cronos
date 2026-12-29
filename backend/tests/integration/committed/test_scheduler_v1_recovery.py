from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time

import pytest
from sqlalchemy import delete, insert, select, text, update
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
    original_teacher_id: int
    substitute_teacher_id: int
    room_id: int
    course_id: int
    subject_id: int
    substitute_subject_id: int
    room_type_id: int
    block_ids: tuple[int, ...]
    reservation_ids: tuple[int, ...]
    slice_ids: tuple[int, ...]
    availability_ids: tuple[int, ...]
    class_availability_keys: tuple[tuple[int, int], ...]
    lunch_ids: tuple[int, ...]
    meeting_ids: tuple[int, ...]
    event_ids: tuple[int, ...]
    timeslot_ids: tuple[int, ...]
    teacher_ids: tuple[int, ...]
    assignment_ids: tuple[int, ...]
    lesson_ids: tuple[int, ...]
    building_ids: tuple[int, ...] = ()
    class_building_day_ids: tuple[int, ...] = ()
    teacher_role_ids: tuple[int, ...] = ()
    teacher_role_slot_ids: tuple[int, ...] = ()
    student_group_ids: tuple[int, ...] = ()
    student_group_class_ids: tuple[int, ...] = ()
    school_rule_ids: tuple[int, ...] = ()
    school_rule_target_ids: tuple[int, ...] = ()
    second_class_id: int | None = None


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
    class_availability_rows = [
        models.ClassAvailability(
            organization_id=organization_id,
            class_id=seed.class_.id,
            timeslot_id=slot.id,
            score=2,
        )
        for slot in timeslots
    ]
    db_session.add_all(class_availability_rows)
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
    assignment_ids = list(
        (
            await db_session.scalars(
                select(CurricularAssignment.id)
                .where(
                    CurricularAssignment.organization_id == organization_id,
                    CurricularAssignment.school_year_id == seed.year.id,
                )
                .order_by(CurricularAssignment.id)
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
        original_teacher_id=original_teacher.id,
        substitute_teacher_id=substitute.id,
        room_id=seed.room.id,
        course_id=seed.course.id,
        subject_id=seed.subject.id,
        substitute_subject_id=substitute_subject.id,
        room_type_id=seed.subject.room_type_id,
        block_ids=tuple(block_ids),
        reservation_ids=tuple(reservation_ids),
        slice_ids=tuple(slice_ids),
        availability_ids=tuple(row.id for row in availability_rows),
        class_availability_keys=tuple(
            sorted((row.class_id, row.timeslot_id) for row in class_availability_rows)
        ),
        lunch_ids=tuple(row.id for row in lunch_rows),
        meeting_ids=tuple(row.id for row in meetings),
        event_ids=tuple(row.id for row in events),
        timeslot_ids=tuple(sorted(row.id for row in timeslots)),
        teacher_ids=tuple(sorted((original_teacher.id, substitute.id))),
        assignment_ids=tuple(assignment_ids),
        lesson_ids=tuple(sorted(lesson.id for lesson in lessons)),
    )


async def _seed_w25_extras(db_session, fixture: _SnapshotFixture) -> _SnapshotFixture:
    """Give the order test at least two real rows in every snapshot list."""
    organization_id = fixture.organization_id
    first_building = await db_session.scalar(
        select(models.SchoolBuilding)
        .where(models.SchoolBuilding.organization_id == organization_id)
        .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
        .limit(1)
    )
    assert first_building is not None
    original_class = await db_session.get(models.Class, fixture.class_id)
    room = await db_session.get(models.Room, fixture.room_id)
    original_teacher = await db_session.get(models.Teacher, fixture.original_teacher_id)
    substitute = await db_session.get(models.Teacher, fixture.substitute_teacher_id)
    assert original_class is not None
    assert room is not None
    assert original_teacher is not None
    assert substitute is not None
    original_class.home_room_id = fixture.room_id
    original_class.building_id = first_building.id
    room.building_id = first_building.id
    original_teacher.lunch_required = False
    substitute.lunch_required = False
    new_teacher = await create_teacher_profile(
        db_session, organization_id=organization_id, name="Professor W25 B"
    )
    polo = models.SchoolBuilding(
        organization_id=organization_id,
        name="Polo W25",
        code="P25",
        has_own_grid=False,
        sort_order=1,
    )
    second_class = models.Class(
        name="B W25",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=fixture.course_id,
        organization_id=organization_id,
        building_id=first_building.id,
        home_room_id=fixture.room_id,
        availability_submitted=True,
    )
    db_session.add_all((polo, second_class))
    await db_session.flush()
    second_subject = models.Subject(
        name="História W25",
        organization_id=organization_id,
        room_type_id=fixture.room_type_id,
    )
    db_session.add(second_subject)
    await db_session.flush()
    second_module = models.Module(
        organization_id=organization_id,
        subject_id=second_subject.id,
        name="Módulo B W25",
        required_minutes=100,
        order=1,
    )
    second_assignment = CurricularAssignment(
        organization_id=organization_id,
        school_year_id=fixture.school_year_id,
        class_id=second_class.id,
        subject_id=second_subject.id,
        teacher_id=new_teacher.id,
    )
    second_link = models.ClassSubjectLink(
        organization_id=organization_id,
        class_id=second_class.id,
        subject_id=second_subject.id,
        grade_level=second_class.grade_level,
        teacher_id=new_teacher.id,
    )
    db_session.add_all((second_module, second_assignment, second_link))
    await db_session.flush()
    db_session.add(
        CurricularRequirement(
            organization_id=organization_id,
            assignment_id=second_assignment.id,
            module_id=second_module.id,
            sequence=1,
            required_minutes=100,
        )
    )
    await db_session.execute(
        models.class_subject_module.insert().values(
            organization_id=organization_id,
            class_subject_link_id=second_link.id,
            module_id=second_module.id,
        )
    )
    class_building_days = [
        models.ClassBuildingDay(
            organization_id=organization_id,
            class_id=fixture.class_id,
            building_id=polo.id,
            weekday=0,
        ),
        models.ClassBuildingDay(
            organization_id=organization_id,
            class_id=second_class.id,
            building_id=polo.id,
            weekday=1,
        ),
    ]
    db_session.add_all(class_building_days)
    role_types = [
        models.SchoolRoleType(organization_id=organization_id, name="Direção W25", code="DTW25"),
        models.SchoolRoleType(
            organization_id=organization_id, name="Coordenação W25", code="COW25"
        ),
    ]
    db_session.add_all(role_types)
    await db_session.flush()
    roles = [
        models.TeacherRole(
            organization_id=organization_id,
            teacher_id=new_teacher.id,
            role_type_id=role_types[0].id,
            annual_minutes=1200,
            protected=True,
        ),
        models.TeacherRole(
            organization_id=organization_id,
            teacher_id=new_teacher.id,
            role_type_id=role_types[1].id,
            annual_minutes=1200,
            protected=True,
        ),
    ]
    db_session.add_all(roles)
    await db_session.flush()
    role_slots = [
        models.TeacherRoleSlot(
            organization_id=organization_id,
            teacher_role_id=roles[0].id,
            timeslot_id=fixture.timeslot_ids[0],
            week=1,
        ),
        models.TeacherRoleSlot(
            organization_id=organization_id,
            teacher_role_id=roles[1].id,
            timeslot_id=fixture.timeslot_ids[1],
            week=1,
        ),
    ]
    db_session.add_all(role_slots)
    groups = [
        models.StudentGroup(
            organization_id=organization_id,
            name="Grupo W25 A",
            teacher_id=fixture.original_teacher_id,
            room_id=fixture.room_id,
            weekly_minutes=50,
            lessons_per_day=1,
            starts_on=date(2026, 9, 1),
            ends_on=date(2026, 9, 7),
            class_count=1,
            classes=[
                models.StudentGroupClass(
                    organization_id=organization_id,
                    class_id=fixture.class_id,
                    student_count=5,
                    linked=False,
                )
            ],
        ),
        models.StudentGroup(
            organization_id=organization_id,
            name="Grupo W25 B",
            teacher_id=fixture.substitute_teacher_id,
            room_id=fixture.room_id,
            weekly_minutes=50,
            lessons_per_day=1,
            starts_on=date(2026, 9, 1),
            ends_on=date(2026, 9, 7),
            class_count=1,
            classes=[
                models.StudentGroupClass(
                    organization_id=organization_id,
                    class_id=second_class.id,
                    student_count=5,
                    linked=False,
                )
            ],
        ),
    ]
    db_session.add_all(groups)
    await db_session.flush()
    rules = [
        models.SchoolRule(
            organization_id=organization_id,
            kind="NO_LESSONS",
            strength="HARD",
            target_count=1,
            dates=[date(2027, 7, 5)],
            targets=[
                models.SchoolRuleTarget(
                    organization_id=organization_id, subject_id=fixture.subject_id
                )
            ],
        ),
        models.SchoolRule(
            organization_id=organization_id,
            kind="NO_LESSONS",
            strength="HARD",
            target_count=1,
            dates=[date(2027, 7, 6)],
            targets=[
                models.SchoolRuleTarget(
                    organization_id=organization_id,
                    subject_id=fixture.substitute_subject_id,
                )
            ],
        ),
    ]
    db_session.add_all(rules)
    await db_session.flush()
    availability_rows = list(
        (
            await db_session.scalars(
                select(models.Availability)
                .where(models.Availability.id.in_(fixture.availability_ids))
                .order_by(models.Availability.id)
            )
        ).all()
    )
    assert len(availability_rows) >= 4
    for index, row in enumerate(availability_rows):
        row.score = 0 if index % 2 == 0 else 3
    class_availability_rows = list(
        (
            await db_session.scalars(
                select(models.ClassAvailability)
                .where(
                    models.ClassAvailability.organization_id == organization_id,
                    models.ClassAvailability.class_id == fixture.class_id,
                )
                .order_by(models.ClassAvailability.timeslot_id)
            )
        ).all()
    )
    assert len(class_availability_rows) >= 2
    for row in class_availability_rows:
        row.score = 0
    await db_session.commit()
    return replace(
        fixture,
        teacher_ids=tuple(sorted((*fixture.teacher_ids, new_teacher.id))),
        assignment_ids=tuple(sorted((*fixture.assignment_ids, second_assignment.id))),
        building_ids=(first_building.id, polo.id),
        class_building_day_ids=tuple(row.id for row in class_building_days),
        teacher_role_ids=tuple(row.id for row in roles),
        teacher_role_slot_ids=tuple(row.id for row in role_slots),
        student_group_ids=tuple(row.id for row in groups),
        student_group_class_ids=tuple(row.id for group in groups for row in group.classes),
        school_rule_ids=tuple(row.id for row in rules),
        school_rule_target_ids=tuple(target.id for rule in rules for target in rule.targets),
        second_class_id=second_class.id,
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


async def _reverse_physical_rows_by_column(db_session, model, ids, column_name, temp_value) -> None:
    """Force a non-HOT move of rows that other tables reference by primary key."""
    ordered = sorted(ids)
    if len(ordered) < 2:
        return
    column = getattr(model, column_name)
    original = dict(
        (await db_session.execute(select(model.id, column).where(model.id.in_(ordered)))).all()
    )
    for row_id in ordered:
        await db_session.execute(
            update(model)
            .where(model.id == row_id)
            .values({column: temp_value(row_id, original[row_id])})
            .execution_options(synchronize_session=False)
        )
    for row_id in reversed(ordered):
        await db_session.execute(
            update(model)
            .where(model.id == row_id)
            .values({column: original[row_id]})
            .execution_options(synchronize_session=False)
        )
    await db_session.flush()
    rows = (
        await db_session.execute(text(f"SELECT id FROM {model.__tablename__} ORDER BY ctid"))
    ).all()
    assert [int(row[0]) for row in rows] == list(reversed(ordered))


async def _reverse_parent_child_rows(
    db_session, parent_model, parent_ids, child_model, child_ids
) -> None:
    """Rewrite the heap order of a parent and its children together."""
    parents = sorted(parent_ids)
    children = sorted(child_ids)
    if len(parents) < 2:
        return
    parent_table = parent_model.__table__
    child_table = child_model.__table__
    parent_rows = {
        row["id"]: dict(row)
        for row in (
            await db_session.execute(select(parent_table).where(parent_table.c.id.in_(parents)))
        )
        .mappings()
        .all()
    }
    child_rows = {
        row["id"]: dict(row)
        for row in (
            await db_session.execute(select(child_table).where(child_table.c.id.in_(children)))
        )
        .mappings()
        .all()
        if children
    }
    if children:
        await db_session.execute(delete(child_table).where(child_table.c.id.in_(children)))
    await db_session.execute(delete(parent_table).where(parent_table.c.id.in_(parents)))
    await db_session.flush()
    await db_session.execute(
        insert(parent_table), [parent_rows[row_id] for row_id in reversed(parents)]
    )
    await db_session.flush()
    if children:
        await db_session.execute(
            insert(child_table), [child_rows[row_id] for row_id in reversed(children)]
        )
    await db_session.flush()
    for model, ordered in ((parent_model, parents), (child_model, children)):
        if len(ordered) < 2:
            continue
        rows = (
            await db_session.execute(text(f"SELECT id FROM {model.__tablename__} ORDER BY ctid"))
        ).all()
        assert [int(row[0]) for row in rows] == list(reversed(ordered))


async def _reverse_class_availability(db_session, keys) -> None:
    """Rewrite the heap order of the composite-key class availability rows."""
    ordered = sorted(keys)
    if len(ordered) < 2:
        return
    table = models.ClassAvailability.__table__
    rows = [dict(row) for row in (await db_session.execute(select(table))).mappings().all()]

    def key_of(row):
        return row["class_id"], row["timeslot_id"]

    assert sorted(key_of(row) for row in rows) == ordered
    by_key = {key_of(row): row for row in rows}
    await db_session.execute(delete(table))
    await db_session.execute(insert(table), [by_key[key] for key in reversed(ordered)])
    await db_session.flush()
    check = (
        await db_session.execute(
            text("SELECT class_id, timeslot_id FROM class_availability ORDER BY ctid")
        )
    ).all()
    assert [tuple(row) for row in check] == list(reversed(ordered))


async def _reverse_snapshot_rows(db_session, fixture: _SnapshotFixture) -> None:
    for model, ids in (
        (models.OperationalScheduleBlock, fixture.block_ids),
        (SchedulerRecoveryReservationV1, fixture.reservation_ids),
        (SchedulerLessonSliceV1, fixture.slice_ids),
        (models.Availability, fixture.availability_ids),
        (models.TeacherLunchPreference, fixture.lunch_ids),
        (models.SchoolMeeting, fixture.meeting_ids),
        (models.SchoolCalendarEvent, fixture.event_ids),
        (models.ClassBuildingDay, fixture.class_building_day_ids),
        (models.StudentGroupClass, fixture.student_group_class_ids),
    ):
        await _reverse_physical_rows(db_session, model, ids)
    await _reverse_class_availability(db_session, fixture.class_availability_keys)
    await _reverse_physical_rows_by_column(
        db_session,
        models.Timeslot,
        fixture.timeslot_ids,
        "start_time",
        lambda _row_id, _value: time(0, 1),
    )
    await _reverse_physical_rows_by_column(
        db_session,
        models.Teacher,
        fixture.teacher_ids,
        "process_number",
        lambda row_id, _value: f"__w25_rev_{row_id}",
    )
    await _reverse_physical_rows_by_column(
        db_session,
        CurricularAssignment,
        fixture.assignment_ids,
        "teacher_id",
        lambda _row_id, teacher_id: next(
            teacher for teacher in fixture.teacher_ids if teacher != teacher_id
        ),
    )
    await _reverse_physical_rows_by_column(
        db_session,
        SchedulerLessonV1,
        fixture.lesson_ids,
        "school_date",
        lambda _row_id, _value: date(2099, 1, 1),
    )
    await _reverse_physical_rows_by_column(
        db_session,
        models.SchoolBuilding,
        fixture.building_ids,
        "code",
        lambda row_id, _value: f"REV{row_id}",
    )
    await _reverse_physical_rows_by_column(
        db_session,
        models.StudentGroup,
        fixture.student_group_ids,
        "name",
        lambda row_id, _value: f"REV W25 {row_id}",
    )
    await _reverse_parent_child_rows(
        db_session,
        models.TeacherRole,
        fixture.teacher_role_ids,
        models.TeacherRoleSlot,
        fixture.teacher_role_slot_ids,
    )
    await _reverse_parent_child_rows(
        db_session,
        models.SchoolRule,
        fixture.school_rule_ids,
        models.SchoolRuleTarget,
        fixture.school_rule_target_ids,
    )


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
    base = await _snapshot_fixture(db_session, "order")
    fixture = await _seed_w25_extras(db_session, base)
    before = await _load_recovery_snapshot(db_session, fixture)
    snapshot = before.snapshot
    assert len(fixture.block_ids) == 20
    assert len(fixture.reservation_ids) == 2
    assert len(fixture.building_ids) == 2
    assert len(fixture.class_building_day_ids) == 2
    assert len(fixture.teacher_role_ids) == 2
    assert len(fixture.teacher_role_slot_ids) == 2
    assert len(fixture.student_group_ids) == 2
    assert len(fixture.student_group_class_ids) == 2
    assert len(fixture.school_rule_ids) == 2
    assert len(fixture.school_rule_target_ids) == 2
    assert len(fixture.slice_ids) >= 2
    assert len(snapshot.grid_slots) >= 2
    assert len(snapshot.assignments) >= 2
    assert len(snapshot.blocked_dates) >= 2
    assert len(snapshot.unavailable) >= 2
    assert len(snapshot.soft_unavailable) >= 2
    assert len(snapshot.role_unavailable) >= 2
    assert len(snapshot.protected_lessons) >= 2
    assert len(snapshot.baseline_lessons) >= 2
    assert len(snapshot.reservations) == 2
    assert len(snapshot.teacher_presence) >= 2
    assert len(snapshot.home_rooms) >= 2
    assert len(snapshot.class_building_ids) >= 2
    assert len(snapshot.class_building_days) >= 2
    assert len(snapshot.teacher_roles) >= 2
    assert len(snapshot.protected_role_slots) >= 2
    assert len(snapshot.teacher_meetings) >= 2
    assert len(snapshot.teacher_lunch_blocks) >= 2
    assert len(snapshot.teacher_lunch_days) >= 2
    assert sum(len(lesson.slices) for lesson in snapshot.baseline_lessons) >= 2
    assert snapshot.school_rules is not None
    assert len(snapshot.school_rules.to_dict()["assignment_blocks"]) >= 2
    assert any(
        row.resource_type is UnavailableResource.CLASS and row.resource_id == fixture.class_id
        for row in snapshot.soft_unavailable
    )
    assert any(
        row.resource_type is UnavailableResource.CLASS
        and row.resource_id == fixture.second_class_id
        for row in snapshot.unavailable
    )
    assert (
        len(
            [
                row
                for row in snapshot.unavailable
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
