"""Phase 3 S15: database snapshot, fingerprint and substitute exclusions for roles (W22).

The snapshot loads roles, protected slots, meetings and the school role parameters;
the readiness fingerprint tracks every scheduling-relevant role fact; substitute
diagnostics exclude candidates with `role` and `meeting` reasons (F3-R14, F3-R15).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app import models
from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import SchedulingStrategy
from app.scheduler.domain.capacity import eligible_periods
from app.scheduler.domain.role_capacity import ProtectedRoleSlot, TeacherMeeting, iso_week_of
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularRequirement,
    SchedulerLessonLogV1,
    SchedulerLessonV1,
)
from app.scheduler.infrastructure.operations import record_lesson_log
from app.scheduler.infrastructure.snapshot import load_snapshot
from app.services.scheduler_fingerprint_service import SchedulerFingerprintService
from tests._support.db_fixtures import create_teacher_profile
from tests._support.scheduler_v1 import (
    MOMENT,
    add_lesson,
    seed_generatable_school,
    seed_published_baseline,
)

pytestmark = pytest.mark.postgresql

TZ = "Europe/Lisbon"
MEETING_DATE = date(2026, 9, 21)  # Monday, ISO week 39 of 2026


async def _role_type(db_session, organization_id: int, *, name: str, code: str):
    row = models.SchoolRoleType(
        organization_id=organization_id,
        name=name,
        code=code,
    )
    db_session.add(row)
    await db_session.flush()
    return row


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
    db_session, organization_id: int, *, name: str, code: str
) -> models.SchoolBuilding:
    building = models.SchoolBuilding(
        organization_id=organization_id,
        name=name,
        code=code,
        has_own_grid=True,
        sort_order=1,
    )
    db_session.add(building)
    await db_session.flush()
    return building


async def _add_active_grid(
    db_session,
    organization_id: int,
    building_id: int,
    slots: list[tuple[int, time, time]],
    *,
    effective_date: date = date(2026, 9, 1),
) -> models.GridVersion:
    version = models.GridVersion(
        organization_id=organization_id,
        building_id=building_id,
        effective_date=effective_date,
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


async def _meeting(
    db_session,
    organization_id: int,
    *,
    meeting_date: date,
    start: time,
    end: time,
    mode: str,
    excluded_teacher_ids: tuple[int, ...] = (),
    role_type_id: int | None = None,
):
    meeting = models.SchoolMeeting(
        organization_id=organization_id,
        title="Reunião escolar",
        date=meeting_date,
        start_time=start,
        end_time=end,
        role_type_id=role_type_id,
        participant_mode=mode,
    )
    db_session.add(meeting)
    await db_session.flush()
    for teacher_id in excluded_teacher_ids:
        db_session.add(
            models.SchoolMeetingTeacher(
                organization_id=organization_id,
                meeting_id=meeting.id,
                teacher_id=teacher_id,
            )
        )
    await db_session.flush()
    return meeting


async def test_snapshot_loads_roles_protected_slots_meetings_and_role_parameters(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s15_snapshot_admin",
        clerk_org_id="s15_snapshot_org",
        module_minutes=120,
    )
    organization_id = seed.organization.id
    teacher_id = seed.assignment.teacher_id
    role_type = await _role_type(db_session, organization_id, name="Direção de turma", code="DT")
    protected_type = await _role_type(db_session, organization_id, name="Direção", code="D")
    tuesday_slot = await db_session.scalar(
        select(models.Timeslot).where(
            models.Timeslot.organization_id == organization_id,
            models.Timeslot.day_of_week == 1,
            models.Timeslot.start_time == time(9, 0),
        )
    )
    wednesday_slot = models.Timeslot(
        organization_id=organization_id,
        day_of_week=2,
        start_time=time(10, 0),
        end_time=time(10, 50),
    )
    db_session.add(wednesday_slot)
    await db_session.flush()
    role = models.TeacherRole(
        organization_id=organization_id,
        teacher_id=teacher_id,
        role_type_id=role_type.id,
        annual_minutes=1600,
        protected=False,
    )
    protected_role = models.TeacherRole(
        organization_id=organization_id,
        teacher_id=teacher_id,
        role_type_id=protected_type.id,
        annual_minutes=2400,
        protected=True,
    )
    db_session.add_all((role, protected_role))
    await db_session.flush()
    db_session.add(
        models.TeacherRoleSlot(
            organization_id=organization_id,
            teacher_role_id=protected_role.id,
            timeslot_id=tuesday_slot.id,
            week=1,
        )
    )
    excluded_teachers = [
        await create_teacher_profile(
            db_session, organization_id=organization_id, name=f"Prof. Excluído {index}"
        )
        for index in range(3)
    ]
    await _meeting(
        db_session,
        organization_id,
        meeting_date=MEETING_DATE,
        start=time(9, 0),
        end=time(9, 50),
        mode="ALL_EXCEPT",
        excluded_teacher_ids=tuple(row.id for row in excluded_teachers),
    )
    db_session.add(
        models.OrganizationGridSettings(
            organization_id=organization_id,
            role_weeks_per_year=32,
            role_margin_percent=50,
        )
    )
    await db_session.commit()

    bundle = await load_snapshot(
        db_session,
        organization_id,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        now_utc=datetime(2026, 9, 1, tzinfo=UTC),
        school_year_id=seed.year.id,
    )
    snapshot = bundle.snapshot

    assert snapshot.role_weeks_per_year == 32
    assert snapshot.role_margin_percent == 50
    role_row = next(
        row
        for row in snapshot.teacher_roles
        if row.teacher_id == teacher_id and row.role_type_id == role_type.id
    )
    assert (role_row.annual_minutes, role_row.protected) == (1600, False)
    assert any(
        row.teacher_id == teacher_id and row.role_type_id == protected_type.id and row.protected
        for row in snapshot.teacher_roles
    )
    assert (
        ProtectedRoleSlot(
            teacher_id=teacher_id,
            weekday=1,
            start_local=time(9, 0),
            end_local=time(9, 50),
            week=1,
            alternation_start=None,
        )
        in snapshot.protected_role_slots
    )
    assert (
        TeacherMeeting(
            teacher_id=teacher_id,
            school_date=MEETING_DATE,
            start_local=time(9, 0),
            end_local=time(9, 50),
            role_type_id=None,
        )
        in snapshot.teacher_meetings
    )
    assert not any(
        row.teacher_id in {teacher.id for teacher in excluded_teachers}
        for row in snapshot.teacher_meetings
    )

    monday_period = normalize_period(MEETING_DATE, time(9, 0), time(9, 50), TZ)
    tuesday_period = normalize_period(date(2026, 9, 22), time(9, 0), time(9, 50), TZ)
    assert snapshot.teacher_forbidden(teacher_id, monday_period)
    assert snapshot.teacher_forbidden(teacher_id, tuesday_period)
    eligible = eligible_periods(snapshot, snapshot.assignments[0], bundle.periods)
    assert eligible
    assert monday_period not in eligible
    assert tuesday_period not in eligible
    assert not any(
        period.school_date == tuesday_period.school_date and period.start_local == time(9, 0)
        for period in eligible
    )
    assert not any(period.school_date.weekday() == 1 for period in eligible)

    # 1600 / 32 = 50 weekly; 50% margin -> 25 non-yielding. Available minutes in
    # the meeting week: Wednesday 10:00-10:50 only (Monday and Tuesday are blocked).
    assert snapshot.teacher_available_minutes(teacher_id, 2026, 39) == 50
    assert snapshot.weekly_teaching_cap(teacher_id, 2026, 39) == 25


async def test_fingerprint_tracks_roles_slots_meetings_and_role_parameters(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s15_fp_admin",
        clerk_org_id="s15_fp_org",
    )
    organization_id = seed.organization.id
    teacher_id = seed.assignment.teacher_id
    await db_session.commit()
    service = SchedulerFingerprintService(db_session)

    async def fingerprint():
        return await service.generation_input_fingerprint(
            organization_id,
            seed.year.id,
            models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
        )

    baseline = await fingerprint()
    assert "teacher_roles" not in baseline.snapshot
    assert "teacher_role_slots" not in baseline.snapshot
    assert "school_meetings" not in baseline.snapshot
    assert "role_weeks_per_year" not in baseline.snapshot

    role_type = await _role_type(db_session, organization_id, name="Direção de turma", code="DT")
    role = models.TeacherRole(
        organization_id=organization_id,
        teacher_id=teacher_id,
        role_type_id=role_type.id,
        annual_minutes=4800,
        protected=True,
    )
    db_session.add(role)
    await db_session.flush()
    with_role = await fingerprint()
    assert with_role.value != baseline.value
    assert with_role.snapshot["teacher_roles"] == [
        {
            "teacher_id": teacher_id,
            "role_type_id": role_type.id,
            "annual_minutes": 4800,
            "protected": True,
        }
    ]

    slot = await db_session.scalar(
        select(models.Timeslot).where(
            models.Timeslot.organization_id == organization_id,
            models.Timeslot.day_of_week == 1,
        )
    )
    role_slot = models.TeacherRoleSlot(
        organization_id=organization_id,
        teacher_role_id=role.id,
        timeslot_id=slot.id,
        week=1,
    )
    db_session.add(role_slot)
    await db_session.flush()
    with_slot = await fingerprint()
    assert with_slot.value != with_role.value
    assert with_slot.snapshot["teacher_role_slots"] == [
        {"teacher_id": teacher_id, "timeslot_id": slot.id, "week": 1}
    ]

    meeting = await _meeting(
        db_session,
        organization_id,
        meeting_date=MEETING_DATE,
        start=time(9, 0),
        end=time(10, 0),
        mode="LISTED",
    )
    db_session.add(
        models.SchoolMeetingTeacher(
            organization_id=organization_id,
            meeting_id=meeting.id,
            teacher_id=teacher_id,
        )
    )
    await db_session.flush()
    with_meeting = await fingerprint()
    assert with_meeting.value != with_slot.value
    assert with_meeting.snapshot["school_meetings"] == [
        {
            "date": "2026-09-21",
            "start_time": "09:00:00",
            "end_time": "10:00:00",
            "role_type_id": None,
            "participant_mode": "LISTED",
            "teacher_ids": [teacher_id],
        }
    ]

    settings = models.OrganizationGridSettings(
        organization_id=organization_id,
        role_weeks_per_year=40,
        role_margin_percent=50,
    )
    db_session.add(settings)
    await db_session.flush()
    with_defaults = await fingerprint()
    assert with_defaults.snapshot["role_weeks_per_year"] == 40
    assert with_defaults.snapshot["role_margin_percent"] == 50

    settings.role_margin_percent = 25
    await db_session.flush()
    with_margin = await fingerprint()
    assert with_margin.value != with_defaults.value
    assert with_margin.snapshot["role_margin_percent"] == 25

    settings.role_weeks_per_year = 32
    await db_session.flush()
    with_weeks = await fingerprint()
    assert with_weeks.value != with_margin.value
    assert with_weeks.snapshot["role_weeks_per_year"] == 32


async def _occurrence_school(db_session, *, suffix: str):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id=f"s15_occ_a{suffix}",
        clerk_org_id=f"s15_occ_org{suffix}",
        module_minutes=100,
    )
    await db_session.commit()
    version = await seed_published_baseline(db_session, seed)
    lesson = await db_session.scalar(
        select(SchedulerLessonV1)
        .where(SchedulerLessonV1.organization_id == seed.organization.id)
        .order_by(SchedulerLessonV1.school_date, SchedulerLessonV1.id)
        .limit(1)
    )
    assert lesson is not None
    subject = models.Subject(
        name="Matemática S15",
        organization_id=seed.organization.id,
        room_type_id=seed.subject.room_type_id,
    )
    db_session.add(subject)
    await db_session.flush()
    module = models.Module(
        organization_id=seed.organization.id,
        subject_id=subject.id,
        name="Módulo S15",
        required_minutes=100,
        order=1,
    )
    teacher = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name="Prof. Candidato S15"
    )
    db_session.add(module)
    await db_session.flush()
    assignment = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=seed.class_.id,
        subject_id=subject.id,
        teacher_id=teacher.id,
    )
    db_session.add(assignment)
    await db_session.flush()
    db_session.add(
        CurricularRequirement(
            organization_id=seed.organization.id,
            assignment_id=assignment.id,
            module_id=module.id,
            sequence=3,
            required_minutes=100,
        )
    )
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status="OCCURRENCE",
        summary="Falta registada.",
        notes=None,
        now_utc=MOMENT,
        planning_relevant=True,
    )
    await db_session.commit()
    return seed, version, lesson, teacher, assignment


async def _candidate_diagnostics(
    db_session, seed, *, lesson_db_id: int | None = None
) -> tuple[dict, dict]:
    page = await occurrences_v1.list_occurrences(db_session, seed.organization.id)
    item = (
        next(row for row in page["items"] if row["lesson_db_id"] == lesson_db_id)
        if lesson_db_id is not None
        else page["items"][0]
    )
    diagnostics = await occurrences_v1.get_substitute_diagnostics(
        db_session, seed.organization.id, item["id"]
    )
    return diagnostics, diagnostics["candidates"][0]


def _lesson_local_times(lesson: SchedulerLessonV1, timezone: str) -> tuple[time, time]:
    zone = ZoneInfo(timezone)
    start = lesson.starts_at.astimezone(zone)
    end = lesson.ends_at.astimezone(zone)
    return start.time(), end.time()


async def test_f3_r15_meeting_excludes_the_participating_substitute(db_session):
    seed, _version, lesson, teacher, _assignment = await _occurrence_school(
        db_session, suffix="_meeting"
    )
    diagnostics, candidate = await _candidate_diagnostics(db_session, seed)
    assert candidate["teacher_id"] == teacher.id
    assert candidate["eligible"] is True

    start, end = _lesson_local_times(lesson, seed.year.timezone)
    await _meeting(
        db_session,
        seed.organization.id,
        meeting_date=lesson.school_date,
        start=start,
        end=end,
        mode="ALL",
    )
    await db_session.commit()

    diagnostics, candidate = await _candidate_diagnostics(db_session, seed)

    assert candidate["eligible"] is False
    assert {row["code"] for row in candidate["exclusions"]} == {"meeting"}
    assert diagnostics["eligible_count"] == 0
    assert diagnostics["setup_actions"] == ["availability"]


async def test_protected_role_slot_excludes_the_substitute_with_role_reason(db_session):
    seed, _version, lesson, teacher, _assignment = await _occurrence_school(
        db_session, suffix="_slot"
    )
    start, end = _lesson_local_times(lesson, seed.year.timezone)
    role_type = await _role_type(db_session, seed.organization.id, name="Direção", code="D")
    role = models.TeacherRole(
        organization_id=seed.organization.id,
        teacher_id=teacher.id,
        role_type_id=role_type.id,
        annual_minutes=4800,
        protected=True,
    )
    db_session.add(role)
    await db_session.flush()
    timeslot = await db_session.scalar(
        select(models.Timeslot).where(
            models.Timeslot.organization_id == seed.organization.id,
            models.Timeslot.day_of_week == lesson.school_date.weekday(),
            models.Timeslot.start_time == start,
            models.Timeslot.end_time == end,
        )
    )
    if timeslot is None:
        timeslot = models.Timeslot(
            organization_id=seed.organization.id,
            day_of_week=lesson.school_date.weekday(),
            start_time=start,
            end_time=end,
        )
        db_session.add(timeslot)
        await db_session.flush()
    db_session.add(
        models.TeacherRoleSlot(
            organization_id=seed.organization.id,
            teacher_role_id=role.id,
            timeslot_id=timeslot.id,
            week=1,
        )
    )
    await db_session.commit()

    _diagnostics, candidate = await _candidate_diagnostics(db_session, seed)

    assert candidate["eligible"] is False
    assert {row["code"] for row in candidate["exclusions"]} == {"role"}


async def test_weekly_role_capacity_excludes_the_substitute_with_role_reason(db_session):
    seed, _version, _lesson, teacher, _assignment = await _occurrence_school(
        db_session, suffix="_cap"
    )
    role_type = await _role_type(
        db_session, seed.organization.id, name="Direção de curso", code="DC"
    )
    db_session.add(
        models.TeacherRole(
            organization_id=seed.organization.id,
            teacher_id=teacher.id,
            role_type_id=role_type.id,
            annual_minutes=1_000_000,
            protected=False,
        )
    )
    await db_session.commit()

    _diagnostics, candidate = await _candidate_diagnostics(db_session, seed)

    assert candidate["eligible"] is False
    assert {row["code"] for row in candidate["exclusions"]} == {"role"}


def _local_utc_interval(
    school_date: date, start: time, end: time, timezone: str
) -> tuple[datetime, datetime]:
    zone = ZoneInfo(timezone)
    return (
        datetime.combine(school_date, start, tzinfo=zone).astimezone(UTC),
        datetime.combine(school_date, end, tzinfo=zone).astimezone(UTC),
    )


async def test_occurrence_role_cap_does_not_double_count_joint_lesson_siblings(db_session):
    seed, version, lesson, teacher, assignment = await _occurrence_school(
        db_session, suffix="_joint_siblings"
    )
    organization_id = seed.organization.id
    role_type = await _role_type(db_session, organization_id, name="Direção de turma", code="DT")
    db_session.add(
        models.OrganizationGridSettings(
            organization_id=organization_id,
            role_weeks_per_year=40,
            role_margin_percent=100,
        )
    )
    db_session.add(
        models.TeacherRole(
            organization_id=organization_id,
            teacher_id=teacher.id,
            role_type_id=role_type.id,
            annual_minutes=1600,
            protected=False,
        )
    )
    second_class = models.Class(
        organization_id=organization_id,
        name="Turma conjunta S15",
        size=20,
        start_year=seed.class_.start_year,
        end_year=seed.class_.end_year,
        grade_level=seed.class_.grade_level,
        course_id=seed.course.id,
        building_id=seed.class_.building_id,
    )
    db_session.add(second_class)
    await db_session.flush()
    second_assignment = CurricularAssignment(
        organization_id=organization_id,
        school_year_id=seed.year.id,
        class_id=second_class.id,
        subject_id=assignment.subject_id,
        teacher_id=teacher.id,
    )
    db_session.add(second_assignment)
    await db_session.flush()
    start, end = _local_utc_interval(
        lesson.school_date, time(11, 0), time(11, 50), seed.year.timezone
    )
    for sibling_assignment_id in (assignment.id, second_assignment.id):
        await add_lesson(
            db_session,
            seed,
            version,
            stable_key="joint-candidate-sibling",
            school_date=lesson.school_date,
            start=start,
            end=end,
            room_id=seed.room.id,
            assignment_id=sibling_assignment_id,
        )
    await db_session.commit()

    _diagnostics, candidate = await _candidate_diagnostics(db_session, seed, lesson_db_id=lesson.id)

    # Available week: Monday and Tuesday 50 minutes = 100; margin 100% -> cap 100.
    # The two joint sibling rows are one 50-minute lesson; with the 50-minute
    # proposed lesson the week uses exactly 100 minutes and must stay eligible.
    assert candidate["eligible"] is True, candidate["exclusions"]


async def test_occurrence_role_cap_counts_an_active_substitute_block(db_session):
    seed, version, lesson, teacher, assignment = await _occurrence_school(
        db_session, suffix="_active_block"
    )
    organization_id = seed.organization.id
    _diagnostics, baseline = await _candidate_diagnostics(db_session, seed, lesson_db_id=lesson.id)
    assert baseline["eligible"] is True
    role_type = await _role_type(db_session, organization_id, name="Direção de curso", code="DC")
    db_session.add(
        models.TeacherRole(
            organization_id=organization_id,
            teacher_id=teacher.id,
            role_type_id=role_type.id,
            annual_minutes=1600,
            protected=False,
        )
    )
    slot = await db_session.scalar(
        select(models.Timeslot)
        .where(models.Timeslot.organization_id == organization_id)
        .order_by(models.Timeslot.id)
    )
    assert slot is not None
    block_date = lesson.school_date + timedelta(days=1)
    source_start, source_end = _local_utc_interval(
        block_date, time(11, 0), time(11, 50), seed.year.timezone
    )
    source = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="block-source",
        school_date=block_date,
        start=source_start,
        end=source_end,
        room_id=seed.room.id,
    )
    await record_lesson_log(
        db_session,
        organization_id,
        membership_id=seed.membership.id,
        lesson_id=source.id,
        status="OCCURRENCE",
        summary="Aula substituída.",
        notes=None,
        now_utc=MOMENT,
        planning_relevant=True,
    )
    log_id = await db_session.scalar(
        select(SchedulerLessonLogV1.id).where(
            SchedulerLessonLogV1.organization_id == organization_id,
            SchedulerLessonLogV1.lesson_id == source.id,
        )
    )
    db_session.add(
        models.OperationalScheduleBlock(
            organization_id=organization_id,
            origin_kind=models.OperationalBlockOrigin.V1,
            source_occurrence_revision=1,
            source_v1_lesson_log_id=log_id,
            substitute_curricular_assignment_id=assignment.id,
            date=block_date,
            timeslot_id=slot.id,
            room_id=seed.room.id,
            class_id=seed.class_.id,
            teacher_id=teacher.id,
            subject_id=assignment.subject_id,
            status=models.OperationalBlockStatus.ACTIVE,
            execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
        )
    )
    await db_session.commit()

    _diagnostics, candidate = await _candidate_diagnostics(db_session, seed, lesson_db_id=lesson.id)

    # Reserve 20 (80 cap); the active block (50) plus the proposal (50) exceeds it.
    assert candidate["eligible"] is False
    assert "role" in {row["code"] for row in candidate["exclusions"]}


async def test_occurrence_role_cap_counts_hard_teacher_unavailable_rules(db_session):
    seed, _version, lesson, teacher, _assignment = await _occurrence_school(
        db_session, suffix="_constraint"
    )
    organization_id = seed.organization.id
    _diagnostics, baseline = await _candidate_diagnostics(db_session, seed, lesson_db_id=lesson.id)
    assert baseline["eligible"] is True
    role_type = await _role_type(db_session, organization_id, name="Direção", code="D")
    db_session.add(
        models.TeacherRole(
            organization_id=organization_id,
            teacher_id=teacher.id,
            role_type_id=role_type.id,
            annual_minutes=1600,
            protected=False,
        )
    )
    start, end = _lesson_local_times(lesson, seed.year.timezone)
    slot = await db_session.scalar(
        select(models.Timeslot).where(
            models.Timeslot.organization_id == organization_id,
            models.Timeslot.day_of_week == lesson.school_date.weekday(),
            models.Timeslot.start_time == start,
            models.Timeslot.end_time == end,
        )
    )
    assert slot is not None
    db_session.add(
        models.SchoolRule(
            organization_id=organization_id,
            kind="UNAVAILABLE",
            strength="HARD",
            target_count=1,
            weekdays=[slot.day_of_week],
            start_time=slot.start_time,
            end_time=slot.end_time,
            targets=[
                models.SchoolRuleTarget(
                    organization_id=organization_id,
                    teacher_id=teacher.id,
                )
            ],
        )
    )
    await db_session.commit()

    _diagnostics, candidate = await _candidate_diagnostics(db_session, seed, lesson_db_id=lesson.id)

    # The rule blocks the 50-minute slot: available 50 - reserve 20 = cap 30,
    # so the 50-minute proposal cannot fit.
    assert candidate["eligible"] is False
    assert "role" in {row["code"] for row in candidate["exclusions"]}


async def test_occurrence_role_cap_uses_earliest_active_grid_version_before_effective_date(
    db_session,
):
    seed, _version, lesson, teacher, _assignment = await _occurrence_school(
        db_session, suffix="_early_grid"
    )
    organization_id = seed.organization.id
    role_type = await _role_type(db_session, organization_id, name="Direção", code="D")
    db_session.add(
        models.OrganizationGridSettings(
            organization_id=organization_id,
            role_weeks_per_year=40,
            role_margin_percent=100,
        )
    )
    db_session.add(
        models.TeacherRole(
            organization_id=organization_id,
            teacher_id=teacher.id,
            role_type_id=role_type.id,
            annual_minutes=1600,
            protected=False,
        )
    )
    start, end = _lesson_local_times(lesson, seed.year.timezone)
    legacy_slots = (
        await db_session.scalars(
            select(models.Timeslot).where(
                models.Timeslot.organization_id == organization_id,
                models.Timeslot.grid_version_id.is_(None),
            )
        )
    ).all()
    for slot in legacy_slots:
        await db_session.delete(slot)
    building = await _first_building(db_session, organization_id)
    version = await _add_active_grid(
        db_session,
        organization_id,
        building.id,
        [(lesson.school_date.weekday(), start, end)],
        effective_date=lesson.school_date + timedelta(days=7),
    )
    assert version.effective_date > lesson.school_date
    await db_session.commit()

    _diagnostics, candidate = await _candidate_diagnostics(db_session, seed, lesson_db_id=lesson.id)

    # Before its effective date the earliest ACTIVE version still applies,
    # exactly as select_effective_grid_version and the snapshot resolve it.
    assert candidate["eligible"] is True, candidate["exclusions"]


async def test_multi_building_role_cap_treats_active_substitute_block_as_teacher_wide(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s15_multi_block_admin",
        clerk_org_id="s15_multi_block_org",
        module_minutes=100,
    )
    organization_id = seed.organization.id
    teacher_id = seed.assignment.teacher_id
    polo = await _first_building(db_session, organization_id)
    sede = await _add_building(db_session, organization_id, name="Sede", code="SD")
    slots = [(0, time(9), time(10)), (1, time(9), time(10))]
    polo_version = await _add_active_grid(db_session, organization_id, polo.id, slots)
    await _add_active_grid(db_session, organization_id, sede.id, slots)
    seed.class_.building_id = polo.id
    seed.room.building_id = polo.id
    role_type = await _role_type(db_session, organization_id, name="Direção de turma", code="DT")
    db_session.add(
        models.TeacherRole(
            organization_id=organization_id,
            teacher_id=teacher_id,
            role_type_id=role_type.id,
            annual_minutes=4800,
            protected=False,
        )
    )
    version = await seed_published_baseline(db_session, seed)
    source_date = date(2026, 9, 8)
    source_start, source_end = _local_utc_interval(
        source_date, time(11), time(12), seed.year.timezone
    )
    source = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="999001",
        school_date=source_date,
        start=source_start,
        end=source_end,
        room_id=seed.room.id,
    )
    await record_lesson_log(
        db_session,
        organization_id,
        membership_id=seed.membership.id,
        lesson_id=source.id,
        status="OCCURRENCE",
        summary="Aula substituída.",
        notes=None,
        now_utc=MOMENT,
        planning_relevant=True,
    )
    log_id = await db_session.scalar(
        select(SchedulerLessonLogV1.id).where(
            SchedulerLessonLogV1.organization_id == organization_id,
            SchedulerLessonLogV1.lesson_id == source.id,
        )
    )
    block_date = date(2026, 9, 7)
    monday_slot = await db_session.scalar(
        select(models.Timeslot).where(
            models.Timeslot.organization_id == organization_id,
            models.Timeslot.grid_version_id == polo_version.id,
            models.Timeslot.day_of_week == 0,
        )
    )
    assert monday_slot is not None
    db_session.add(
        models.OperationalScheduleBlock(
            organization_id=organization_id,
            origin_kind=models.OperationalBlockOrigin.V1,
            source_occurrence_revision=1,
            source_v1_lesson_log_id=log_id,
            substitute_curricular_assignment_id=seed.assignment.id,
            date=block_date,
            timeslot_id=monday_slot.id,
            room_id=seed.room.id,
            class_id=seed.class_.id,
            teacher_id=teacher_id,
            subject_id=seed.subject.id,
            status=models.OperationalBlockStatus.ACTIVE,
            execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
        )
    )
    await db_session.commit()

    bundle = await load_snapshot(
        db_session,
        organization_id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )
    snapshot = bundle.snapshot
    iso_year, iso_week = iso_week_of(block_date)

    # Both buildings have Mon+Tue 09:00-10:00; the block occupies Monday for the
    # teacher everywhere, leaving only Tuesday: 60 available - 60 reserve = cap 0.
    assert snapshot.teacher_available_minutes(teacher_id, iso_year, iso_week) == 60
    assert snapshot.weekly_teaching_cap(teacher_id, iso_year, iso_week) == 0


async def test_occurrence_role_cap_ignores_a_substituted_joint_lesson_by_stable_key(db_session):
    seed, version, lesson, teacher, assignment = await _occurrence_school(
        db_session, suffix="_joint_substituted"
    )
    organization_id = seed.organization.id
    role_type = await _role_type(db_session, organization_id, name="Direção de curso", code="DC")
    db_session.add(
        models.TeacherRole(
            organization_id=organization_id,
            teacher_id=teacher.id,
            role_type_id=role_type.id,
            annual_minutes=3200,
            protected=False,
        )
    )
    second_class = models.Class(
        organization_id=organization_id,
        name="Turma conjunta substituída S15",
        size=20,
        start_year=seed.class_.start_year,
        end_year=seed.class_.end_year,
        grade_level=seed.class_.grade_level,
        course_id=seed.course.id,
        building_id=seed.class_.building_id,
    )
    db_session.add(second_class)
    await db_session.flush()
    second_assignment = CurricularAssignment(
        organization_id=organization_id,
        school_year_id=seed.year.id,
        class_id=second_class.id,
        subject_id=assignment.subject_id,
        teacher_id=teacher.id,
    )
    db_session.add(second_assignment)
    await db_session.flush()
    start, end = _local_utc_interval(
        lesson.school_date, time(11, 0), time(11, 50), seed.year.timezone
    )
    first_sibling = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="joint-substituted-sibling",
        school_date=lesson.school_date,
        start=start,
        end=end,
        room_id=seed.room.id,
        assignment_id=assignment.id,
    )
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="joint-substituted-sibling",
        school_date=lesson.school_date,
        start=start,
        end=end,
        room_id=seed.room.id,
        assignment_id=second_assignment.id,
    )
    await record_lesson_log(
        db_session,
        organization_id,
        membership_id=seed.membership.id,
        lesson_id=first_sibling.id,
        status="OCCURRENCE",
        summary="Aula conjunta substituída.",
        notes=None,
        now_utc=MOMENT,
        planning_relevant=True,
    )
    log_id = await db_session.scalar(
        select(SchedulerLessonLogV1.id).where(
            SchedulerLessonLogV1.organization_id == organization_id,
            SchedulerLessonLogV1.lesson_id == first_sibling.id,
        )
    )
    block_date = lesson.school_date + timedelta(days=1)
    block_slot = await db_session.scalar(
        select(models.Timeslot)
        .where(
            models.Timeslot.organization_id == organization_id,
            models.Timeslot.day_of_week == block_date.weekday(),
        )
        .order_by(models.Timeslot.id)
    )
    assert block_slot is not None
    db_session.add(
        models.OperationalScheduleBlock(
            organization_id=organization_id,
            origin_kind=models.OperationalBlockOrigin.V1,
            source_occurrence_revision=1,
            source_v1_lesson_log_id=log_id,
            substitute_curricular_assignment_id=seed.assignment.id,
            date=block_date,
            timeslot_id=block_slot.id,
            room_id=seed.room.id,
            class_id=seed.class_.id,
            teacher_id=seed.assignment.teacher_id,
            subject_id=seed.subject.id,
            status=models.OperationalBlockStatus.ACTIVE,
            execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
        )
    )
    await db_session.commit()

    _diagnostics, candidate = await _candidate_diagnostics(db_session, seed, lesson_db_id=lesson.id)

    # Cap 60: the proposed 50-minute occurrence fits; the substituted joint lesson
    # no longer counts against teacher A even through its remaining sibling row.
    assert candidate["eligible"] is True, candidate["exclusions"]
