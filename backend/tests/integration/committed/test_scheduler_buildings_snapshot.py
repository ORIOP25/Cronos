"""Phase 3 S10: buildings in snapshot, fingerprint and preflight.

Covers F3-R05 (class moves building on cutoff weekdays), F3-R18 (mid-year move
keeps protected lessons), W11 preflight warnings and room eligibility per
building/day, W15 reservations follow the class building grid, W19 fingerprint
inputs and F3-I08 single-building legacy shape.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy import select

from app import models
from app.scheduler.domain.candidate import (
    CandidateSchedule,
    ClassBuildingDayRule,
    SchedulingStrategy,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import validate_candidate
from app.scheduler.domain.capacity import eligible_periods, rooms_for
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.models import (
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
)
from app.scheduler.infrastructure.snapshot import load_snapshot
from app.services.preflight_service import PreflightService, _weekly_availability_minutes
from app.services.scheduler_fingerprint_service import SchedulerFingerprintService
from tests._support.scheduler_v1 import (
    MOMENT,
    add_lesson,
    add_version,
    seed_generatable_school,
)

pytestmark = pytest.mark.postgresql

CUTOFF_WEDNESDAY = date(2026, 9, 9)
FIRST_WEDNESDAY = date(2026, 9, 2)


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


def _period_of(periods, day: date, start: time):
    return next(
        period for period in periods if period.school_date == day and period.start_local == start
    )


async def test_f3_r05_class_moves_building_on_cutoff_weekdays(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s10-r05-admin",
        clerk_org_id="s10-r05-org",
        module_minutes=120,
    )
    polo = await _first_building(db_session, seed.organization.id)
    sede = await _add_building(db_session, seed.organization.id, name="Sede", code="SD")
    await _active_grid(db_session, seed.organization.id, polo.id, [(2, time(9), time(10))])
    await _active_grid(db_session, seed.organization.id, sede.id, [(2, time(8, 30), time(9, 30))])
    room_sede = models.Room(
        organization_id=seed.organization.id,
        name="Sala Sede",
        capacity=25,
        room_type_id=seed.room.room_type_id,
        building_id=sede.id,
    )
    seed.class_.building_id = polo.id
    db_session.add(room_sede)
    db_session.add(
        models.ClassBuildingDay(
            organization_id=seed.organization.id,
            class_id=seed.class_.id,
            building_id=sede.id,
            weekday=2,
            valid_from=CUTOFF_WEDNESDAY,
        )
    )
    await db_session.commit()

    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )
    snapshot = bundle.snapshot

    assert snapshot.class_building_days == (
        ClassBuildingDayRule(seed.class_.id, 2, sede.id, CUTOFF_WEDNESDAY, None),
    )
    assert snapshot.class_building_ids == {seed.class_.id: polo.id}
    assert dict(snapshot.room_building) == {
        seed.room.id: polo.id,
        room_sede.id: sede.id,
    }
    assert dict(snapshot.building_grid) == {polo.id: polo.id, sede.id: sede.id}
    assert snapshot.travel_minutes == 30
    assert snapshot.class_building_on(seed.class_.id, FIRST_WEDNESDAY) == polo.id
    assert snapshot.class_building_on(seed.class_.id, CUTOFF_WEDNESDAY) == sede.id
    assert snapshot.grid_building_for_class_on(seed.class_.id, FIRST_WEDNESDAY) == polo.id
    assert snapshot.grid_building_for_class_on(seed.class_.id, CUTOFF_WEDNESDAY) == sede.id

    pre_polo = _period_of(bundle.periods, FIRST_WEDNESDAY, time(9))
    pre_sede = _period_of(bundle.periods, FIRST_WEDNESDAY, time(8, 30))
    post_polo = _period_of(bundle.periods, CUTOFF_WEDNESDAY, time(9))
    post_sede = _period_of(bundle.periods, CUTOFF_WEDNESDAY, time(8, 30))
    assert pre_polo.building_id == polo.id
    assert pre_sede.building_id == sede.id
    assert post_polo.building_id == polo.id
    assert post_sede.building_id == sede.id

    (assignment,) = snapshot.assignments
    assert rooms_for(snapshot, assignment, pre_polo) == frozenset({seed.room.id})
    assert rooms_for(snapshot, assignment, post_sede) == frozenset({room_sede.id})
    eligible = eligible_periods(snapshot, assignment, bundle.periods)
    assert [
        (p.start_local, p.building_id) for p in eligible if p.school_date == FIRST_WEDNESDAY
    ] == [(time(9), polo.id)]
    assert [
        (p.start_local, p.building_id) for p in eligible if p.school_date == CUTOFF_WEDNESDAY
    ] == [(time(8, 30), sede.id)]

    candidate = construct_schedule(snapshot, bundle.periods)

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid is True
    lessons = sorted(candidate.lessons, key=lambda row: row.period.start_utc)
    assert [
        (row.period.school_date, row.period.start_local, row.period.building_id, row.room_id)
        for row in lessons
    ] == [
        (FIRST_WEDNESDAY, time(9), polo.id, seed.room.id),
        (CUTOFF_WEDNESDAY, time(8, 30), sede.id, room_sede.id),
    ]


async def test_f3_r18_mid_year_class_move_keeps_protected_lesson_in_old_building(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s10-r18-admin",
        clerk_org_id="s10-r18-org",
        module_minutes=60,
    )
    polo = await _first_building(db_session, seed.organization.id)
    sede = await _add_building(db_session, seed.organization.id, name="Sede", code="SD")
    await _active_grid(
        db_session, seed.organization.id, polo.id, [(0, time(9), time(10)), (1, time(9), time(10))]
    )
    await _active_grid(
        db_session,
        seed.organization.id,
        sede.id,
        [(0, time(8, 30), time(9, 30)), (1, time(8, 30), time(9, 30))],
    )
    room_sede = models.Room(
        organization_id=seed.organization.id,
        name="Sala Sede",
        capacity=25,
        room_type_id=seed.room.room_type_id,
        building_id=sede.id,
    )
    db_session.add(room_sede)
    version = await add_version(db_session, seed, status="ACTIVE", approved_at=MOMENT)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="101",
        school_date=date(2026, 9, 1),
        start=datetime(2026, 9, 1, 8, 0, tzinfo=UTC),
        end=datetime(2026, 9, 1, 9, 0, tzinfo=UTC),
        credit_minutes=60,
        room_id=seed.room.id,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            module_id=seed.module.id,
            offset_minutes=0,
            minutes=60,
        )
    )
    seed.class_.building_id = polo.id
    await db_session.flush()

    # Mid-year move: the past/protected lesson was given in the old building.
    seed.class_.building_id = sede.id
    await db_session.commit()

    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )
    snapshot = bundle.snapshot

    assert snapshot.class_building_ids[seed.class_.id] == sede.id
    assert snapshot.room_building[seed.room.id] == polo.id
    assert snapshot.room_building[room_sede.id] == sede.id
    assert len(snapshot.protected_lessons) == 1
    protected = snapshot.protected_lessons[0]
    assert (
        protected.period.school_date,
        protected.period.start_local,
        protected.period.end_local,
        protected.room_id,
    ) == (date(2026, 9, 1), time(9), time(10), seed.room.id)

    future_day = date(2026, 11, 3)
    assert snapshot.grid_building_for_class_on(seed.class_.id, future_day) == sede.id
    (assignment,) = snapshot.assignments
    future = [
        period
        for period in eligible_periods(snapshot, assignment, bundle.periods)
        if period.school_date == future_day
    ]
    assert [(period.start_local, period.building_id) for period in future] == [
        (time(8, 30), sede.id)
    ]
    assert rooms_for(snapshot, assignment, future[0]) == frozenset({room_sede.id})
    candidate = CandidateSchedule(snapshot.protected_lessons)
    assert validate_candidate(snapshot, candidate).valid is True


async def test_class_availability_marks_do_not_collide_across_buildings(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s10-colesign-admin",
        clerk_org_id="s10-colesign-org",
        module_minutes=60,
    )
    polo = await _first_building(db_session, seed.organization.id)
    sede = await _add_building(db_session, seed.organization.id, name="Sede", code="SD")
    await _active_grid(db_session, seed.organization.id, polo.id, [(0, time(9), time(10))])
    await _active_grid(db_session, seed.organization.id, sede.id, [(0, time(9), time(10))])
    polo_slot = await db_session.scalar(
        select(models.Timeslot)
        .join(models.GridVersion, models.GridVersion.id == models.Timeslot.grid_version_id)
        .where(
            models.Timeslot.organization_id == seed.organization.id,
            models.GridVersion.building_id == polo.id,
        )
    )
    assert polo_slot is not None
    teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    teacher.availability_submitted = True
    db_session.add(
        models.Availability(
            organization_id=seed.organization.id,
            teacher_id=teacher.id,
            timeslot_id=polo_slot.id,
            score=2,
        )
    )
    await db_session.commit()

    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )
    snapshot = bundle.snapshot
    monday = date(2026, 9, 7)
    periods = [
        period
        for period in bundle.periods
        if period.school_date == monday and period.start_local == time(9)
    ]
    polo_period = next(period for period in periods if period.building_id == polo.id)
    sede_period = next(period for period in periods if period.building_id == sede.id)
    hard = snapshot.hard_unavailable_on(UnavailableResource.TEACHER, teacher.id, monday)

    assert not any(row.period == polo_period for row in hard)
    assert any(row.period == sede_period for row in hard)


async def test_f3_r27_external_venue_snapshot_uses_home_grid_and_venue_rooms(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s10-r27-snapshot-admin",
        clerk_org_id="s10-r27-snapshot-org",
        module_minutes=60,
    )
    polo = await _first_building(db_session, seed.organization.id)
    venue = await _add_building(
        db_session,
        seed.organization.id,
        name="Pavilhão",
        code="PV",
        has_own_grid=False,
    )
    await _active_grid(
        db_session,
        seed.organization.id,
        polo.id,
        [(0, time(9), time(10)), (2, time(9), time(10))],
    )
    venue_room = models.Room(
        organization_id=seed.organization.id,
        name="Pavilhão - Sala",
        capacity=25,
        room_type_id=seed.room.room_type_id,
        building_id=venue.id,
    )
    seed.class_.building_id = polo.id
    db_session.add(venue_room)
    db_session.add(
        models.ClassBuildingDay(
            organization_id=seed.organization.id,
            class_id=seed.class_.id,
            building_id=venue.id,
            weekday=2,
        )
    )
    await db_session.commit()

    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )
    snapshot = bundle.snapshot

    assert dict(snapshot.class_building_ids) == {seed.class_.id: polo.id}
    assert dict(snapshot.building_grid) == {polo.id: polo.id}
    assert snapshot.class_building_days == (
        ClassBuildingDayRule(seed.class_.id, 2, venue.id, None, None),
    )
    wednesday = date(2026, 9, 2)
    assert snapshot.class_building_on(seed.class_.id, wednesday) == venue.id
    assert snapshot.grid_building_for_class_on(seed.class_.id, wednesday) == polo.id
    (assignment,) = snapshot.assignments
    wednesday_periods = [period for period in bundle.periods if period.school_date == wednesday]
    assert [(period.start_local, period.building_id) for period in wednesday_periods] == [
        (time(9), polo.id)
    ]
    period = wednesday_periods[0]
    assert rooms_for(snapshot, assignment, period) == frozenset({venue_room.id})
    eligible = eligible_periods(snapshot, assignment, bundle.periods)
    assert [row for row in eligible if row.school_date == wednesday] == [period]


async def test_w15_operational_reservation_and_history_are_busy_in_every_building(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s10-w15-admin",
        clerk_org_id="s10-w15-org",
        module_minutes=60,
    )
    polo = await _first_building(db_session, seed.organization.id)
    sede = await _add_building(db_session, seed.organization.id, name="Sede", code="SD")
    await _active_grid(db_session, seed.organization.id, polo.id, [(0, time(9), time(10))])
    await _active_grid(db_session, seed.organization.id, sede.id, [(0, time(9), time(10))])
    sede_slot = await db_session.scalar(
        select(models.Timeslot)
        .join(models.GridVersion, models.GridVersion.id == models.Timeslot.grid_version_id)
        .where(
            models.Timeslot.organization_id == seed.organization.id,
            models.GridVersion.building_id == sede.id,
        )
    )
    assert sede_slot is not None
    seed.class_.building_id = sede.id
    seed.room.building_id = sede.id
    version = await add_version(db_session, seed, status="ACTIVE", approved_at=MOMENT)
    lesson_date = date(2026, 9, 7)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="101",
        school_date=lesson_date,
        start=datetime(2026, 9, 7, 8, 0, tzinfo=UTC),
        end=datetime(2026, 9, 7, 9, 0, tzinfo=UTC),
        credit_minutes=60,
        room_id=seed.room.id,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            module_id=seed.module.id,
            offset_minutes=0,
            minutes=60,
        )
    )
    log = SchedulerLessonLogV1(
        organization_id=seed.organization.id,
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
    db_session.add(
        models.OperationalScheduleBlock(
            organization_id=seed.organization.id,
            origin_kind=models.OperationalBlockOrigin.V1,
            source_v1_lesson_log_id=log.id,
            substitute_curricular_assignment_id=seed.assignment.id,
            date=lesson_date,
            timeslot_id=sede_slot.id,
            room_id=seed.room.id,
            class_id=seed.class_.id,
            teacher_id=seed.assignment.teacher_id,
            subject_id=seed.subject.id,
            module_id=seed.module.id,
            status=models.OperationalBlockStatus.ACTIVE,
            execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
        )
    )
    await db_session.commit()

    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )
    snapshot = bundle.snapshot

    class_periods = {
        (row.period.school_date, row.period.start_local, row.period.end_local)
        for row in snapshot.unavailable
        if row.resource_type is UnavailableResource.CLASS and row.resource_id == seed.class_.id
    }
    assert class_periods == {(lesson_date, time(9), time(10))}
    assert {row.resource_type for row in snapshot.unavailable} == set(UnavailableResource)
    assert {row.period.building_id for row in snapshot.unavailable} == {None}


async def test_teacher_rule_and_meetings_are_busy_in_every_building(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s19-facts-admin",
        clerk_org_id="s19-facts-org",
        module_minutes=60,
    )
    polo = await _first_building(db_session, seed.organization.id)
    sede = await _add_building(db_session, seed.organization.id, name="Sede", code="SD")
    await _active_grid(db_session, seed.organization.id, polo.id, [(0, time(9), time(10))])
    await _active_grid(
        db_session,
        seed.organization.id,
        sede.id,
        [(0, time(8, 30), time(9, 30)), (1, time(8, 30), time(9, 30))],
    )
    teacher_id = seed.assignment.teacher_id
    db_session.add_all(
        (
            models.SchoolRule(
                organization_id=seed.organization.id,
                kind="UNAVAILABLE",
                strength="HARD",
                target_count=1,
                weekdays=[0],
                start_time=time(9),
                end_time=time(10),
                targets=[
                    models.SchoolRuleTarget(
                        organization_id=seed.organization.id,
                        teacher_id=teacher_id,
                    )
                ],
            ),
            models.SchoolRule(
                organization_id=seed.organization.id,
                kind="UNAVAILABLE",
                strength="HARD",
                target_count=1,
                weekdays=[1],
                targets=[
                    models.SchoolRuleTarget(
                        organization_id=seed.organization.id,
                        teacher_id=teacher_id,
                    )
                ],
            ),
        )
    )
    await db_session.commit()

    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )
    snapshot = bundle.snapshot
    monday, tuesday = date(2026, 9, 7), date(2026, 9, 8)
    for day in (monday, tuesday):
        rows = snapshot.hard_unavailable_on(UnavailableResource.TEACHER, teacher_id, day)
        assert [row.period.building_id for row in rows] == [None]
    sede_monday = next(
        period
        for period in bundle.periods
        if period.school_date == monday and period.building_id == sede.id
    )
    assert any(
        row.overlaps(sede_monday)
        for row in snapshot.hard_unavailable_on(UnavailableResource.TEACHER, teacher_id, monday)
    )


async def test_preflight_warns_teacher_without_marks_in_building(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s10-preflight-warn-admin",
        clerk_org_id="s10-preflight-warn-org",
    )
    seed.year.is_active = True
    # The first building keeps its legacy blocks; the second building has its own grid.
    sede = await _add_building(db_session, seed.organization.id, name="Sede", code="SD")
    await _active_grid(db_session, seed.organization.id, sede.id, [(0, time(8, 30), time(9, 20))])
    room_sede = models.Room(
        organization_id=seed.organization.id,
        name="Sala Sede",
        capacity=25,
        room_type_id=seed.room.room_type_id,
        building_id=sede.id,
    )
    db_session.add(room_sede)
    db_session.add(
        models.ClassBuildingDay(
            organization_id=seed.organization.id,
            class_id=seed.class_.id,
            building_id=sede.id,
            weekday=0,
        )
    )
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            school_start_date=seed.year.start_date,
            school_hard_end_date=seed.year.hard_end_date,
        )
    )
    await db_session.execute(
        models.teacher_subject_link.insert().values(
            organization_id=seed.organization.id,
            teacher_id=seed.assignment.teacher_id,
            subject_id=seed.subject.id,
        )
    )
    polo_slot = await db_session.scalar(
        select(models.Timeslot)
        .where(
            models.Timeslot.organization_id == seed.organization.id,
            models.Timeslot.grid_version_id.is_(None),
        )
        .order_by(models.Timeslot.id)
    )
    assert polo_slot is not None
    teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    teacher.availability_submitted = True
    db_session.add(
        models.Availability(
            organization_id=seed.organization.id,
            teacher_id=teacher.id,
            timeslot_id=polo_slot.id,
            score=2,
        )
    )
    await db_session.commit()

    report = await PreflightService(db_session).evaluate(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        resolve_fingerprint=False,
    )

    warnings = [issue for issue in report.issues if issue.code == "TEACHER_NO_MARKS_IN_BUILDING"]
    assert len(warnings) == 1
    warning = warnings[0]
    assert warning.severity == "WARNING"
    assert warning.route == f"/members?teacher_id={teacher.id}&panel=availability"
    assert warning.context == {
        "teacher_id": teacher.id,
        "building_id": sede.id,
        "building_name": "Sede",
    }
    assert teacher.name in warning.message
    assert "Sede" in warning.message
    assert not [issue for issue in report.issues if issue.severity == "BLOCKER"]
    assert report.status == "READY_WITH_WARNINGS"


async def test_preflight_blocks_missing_room_on_a_class_building_day(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s10-preflight-room-admin",
        clerk_org_id="s10-preflight-room-org",
    )
    sede = await _add_building(db_session, seed.organization.id, name="Sede", code="SD")
    await _active_grid(db_session, seed.organization.id, sede.id, [(2, time(8, 30), time(9, 30))])
    db_session.add(
        models.ClassBuildingDay(
            organization_id=seed.organization.id,
            class_id=seed.class_.id,
            building_id=sede.id,
            weekday=2,
            valid_from=CUTOFF_WEDNESDAY,
        )
    )
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            school_start_date=seed.year.start_date,
            school_hard_end_date=seed.year.hard_end_date,
        )
    )
    await db_session.execute(
        models.teacher_subject_link.insert().values(
            organization_id=seed.organization.id,
            teacher_id=seed.assignment.teacher_id,
            subject_id=seed.subject.id,
        )
    )
    await db_session.commit()

    report = await PreflightService(db_session).evaluate(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        resolve_fingerprint=False,
    )

    room_issues = [issue for issue in report.issues if issue.code == "NO_ELIGIBLE_ROOM"]
    assert len(room_issues) == 1
    issue = room_issues[0]
    assert issue.severity == "BLOCKER"
    assert issue.route == "/rooms"
    assert issue.context == {
        "class_id": seed.class_.id,
        "class_name": seed.class_.name,
        "subject_id": seed.subject.id,
        "subject_name": seed.subject.name,
        "required_room_type_name": "Normal",
        "required_capacity": seed.class_.size,
        "max_available_capacity": None,
        "reason": "NO_ROOM_OF_TYPE",
        "building_id": sede.id,
        "building_name": "Sede",
        "weekday": 2,
        "valid_from": "2026-09-09",
        "valid_until": None,
    }
    assert seed.class_.name in issue.message
    assert "quarta-feira" in issue.message
    assert "Sede" in issue.message
    assert report.status == "BLOCKED"


async def test_preflight_uses_every_building_grid_for_availability_checks(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s10-preflight-multigrid-admin",
        clerk_org_id="s10-preflight-multigrid-org",
        module_minutes=60,
    )
    seed.year.is_active = True
    sede = await _add_building(db_session, seed.organization.id, name="Sede", code="SD")
    await _active_grid(db_session, seed.organization.id, sede.id, [(0, time(8, 30), time(9, 30))])
    room_sede = models.Room(
        organization_id=seed.organization.id,
        name="Sala Sede",
        capacity=25,
        room_type_id=seed.room.room_type_id,
        building_id=sede.id,
    )
    seed.class_.building_id = sede.id
    seed.class_.availability_submitted = True
    db_session.add(room_sede)
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            school_start_date=seed.year.start_date,
            school_hard_end_date=seed.year.hard_end_date,
        )
    )
    await db_session.execute(
        models.teacher_subject_link.insert().values(
            organization_id=seed.organization.id,
            teacher_id=seed.assignment.teacher_id,
            subject_id=seed.subject.id,
        )
    )
    sede_slot = await db_session.scalar(
        select(models.Timeslot)
        .join(models.GridVersion, models.GridVersion.id == models.Timeslot.grid_version_id)
        .where(
            models.Timeslot.organization_id == seed.organization.id,
            models.GridVersion.building_id == sede.id,
        )
    )
    assert sede_slot is not None
    teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    teacher.availability_submitted = True
    teacher.minimum_presence_hours = 1
    teacher.maximum_presence_gap_hours = 0
    teacher.lunch_required = False
    db_session.add(
        models.Availability(
            organization_id=seed.organization.id,
            teacher_id=teacher.id,
            timeslot_id=sede_slot.id,
            score=2,
        )
    )
    db_session.add(
        models.ClassAvailability(
            organization_id=seed.organization.id,
            class_id=seed.class_.id,
            timeslot_id=sede_slot.id,
            score=2,
        )
    )
    await db_session.commit()

    report = await PreflightService(db_session).evaluate(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        resolve_fingerprint=False,
    )

    codes = {issue.code for issue in report.issues}
    assert "MISSING_TEACHER_AVAILABILITY" not in codes
    assert "CLASS_WITHOUT_AVAILABILITY" not in codes
    assert "TEACHER_PRESENCE_IMPOSSIBLE" not in codes
    assert "TEACHER_AVAILABILITY_SHORT" not in codes
    assert not [issue for issue in report.issues if issue.severity == "BLOCKER"]


async def test_preflight_ignores_expired_class_building_day_rules(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s10-preflight-expired-admin",
        clerk_org_id="s10-preflight-expired-org",
    )
    seed.year.is_active = True
    today = date.today()
    expired = today - timedelta(days=2)
    sede = await _add_building(db_session, seed.organization.id, name="Sede", code="SD")
    await _active_grid(db_session, seed.organization.id, sede.id, [(0, time(8, 30), time(9, 20))])
    db_session.add(
        models.ClassBuildingDay(
            organization_id=seed.organization.id,
            class_id=seed.class_.id,
            building_id=sede.id,
            weekday=0,
            valid_from=expired - timedelta(days=10),
            valid_until=expired,
        )
    )
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            school_start_date=seed.year.start_date,
            school_hard_end_date=seed.year.hard_end_date,
        )
    )
    await db_session.execute(
        models.teacher_subject_link.insert().values(
            organization_id=seed.organization.id,
            teacher_id=seed.assignment.teacher_id,
            subject_id=seed.subject.id,
        )
    )
    polo_slot = await db_session.scalar(
        select(models.Timeslot)
        .where(
            models.Timeslot.organization_id == seed.organization.id,
            models.Timeslot.grid_version_id.is_(None),
        )
        .order_by(models.Timeslot.id)
    )
    assert polo_slot is not None
    teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    teacher.availability_submitted = True
    db_session.add(
        models.Availability(
            organization_id=seed.organization.id,
            teacher_id=teacher.id,
            timeslot_id=polo_slot.id,
            score=2,
        )
    )
    await db_session.commit()

    report = await PreflightService(db_session).evaluate(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        resolve_fingerprint=False,
    )

    codes = {issue.code for issue in report.issues}
    assert "NO_ELIGIBLE_ROOM" not in codes
    assert "TEACHER_NO_MARKS_IN_BUILDING" not in codes


async def test_w19_fingerprint_tracks_buildings_days_rooms_classes_and_travel(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s10-w19-admin",
        clerk_org_id="s10-w19-org",
    )
    polo = await _first_building(db_session, seed.organization.id)
    sede = await _add_building(db_session, seed.organization.id, name="Sede", code="SD")
    version = await _active_grid(
        db_session, seed.organization.id, polo.id, [(2, time(9), time(10))]
    )
    settings = models.OrganizationGridSettings(
        organization_id=seed.organization.id,
        travel_minutes=30,
    )
    db_session.add(settings)
    await db_session.commit()

    service = SchedulerFingerprintService(db_session)

    async def fingerprint():
        return await service.generation_input_fingerprint(
            seed.organization.id,
            seed.year.id,
            models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
        )

    baseline = await fingerprint()

    assert baseline.snapshot["buildings"] == [
        {"id": polo.id, "code": "E1", "has_own_grid": True, "sort_order": 0},
        {"id": sede.id, "code": "SD", "has_own_grid": True, "sort_order": 1},
    ]
    assert baseline.snapshot["grid_versions"][0]["building_id"] == polo.id
    assert baseline.snapshot["grid_version"]["building_id"] == polo.id
    room_entry = next(row for row in baseline.snapshot["rooms"] if row["id"] == seed.room.id)
    class_entry = next(row for row in baseline.snapshot["classes"] if row["id"] == seed.class_.id)
    assert room_entry["building_id"] == polo.id
    assert class_entry["building_id"] == polo.id
    assert baseline.snapshot["class_building_days"] == []
    assert baseline.snapshot["travel_minutes"] == 30

    settings.travel_minutes = 45
    await db_session.flush()
    changed_travel = await fingerprint()
    assert changed_travel.value != baseline.value
    assert changed_travel.snapshot["travel_minutes"] == 45
    settings.travel_minutes = 30
    await db_session.flush()

    seed.room.building_id = sede.id
    await db_session.flush()
    changed_room = await fingerprint()
    assert changed_room.value != baseline.value
    assert changed_room.snapshot["rooms"][0]["building_id"] == sede.id
    seed.room.building_id = polo.id
    await db_session.flush()

    seed.class_.building_id = sede.id
    await db_session.flush()
    changed_class = await fingerprint()
    assert changed_class.value != baseline.value
    assert changed_class.snapshot["classes"][0]["building_id"] == sede.id
    seed.class_.building_id = polo.id
    await db_session.flush()

    day = models.ClassBuildingDay(
        organization_id=seed.organization.id,
        class_id=seed.class_.id,
        building_id=sede.id,
        weekday=2,
        valid_from=CUTOFF_WEDNESDAY,
    )
    db_session.add(day)
    await db_session.flush()
    changed_day = await fingerprint()
    assert changed_day.value != baseline.value
    assert changed_day.snapshot["class_building_days"] == [
        {
            "class_id": seed.class_.id,
            "weekday": 2,
            "building_id": sede.id,
            "valid_from": "2026-09-09",
            "valid_until": None,
        }
    ]
    await db_session.delete(day)
    await db_session.flush()

    sede.sort_order = 5
    await db_session.flush()
    changed_order = await fingerprint()
    assert changed_order.value != baseline.value
    assert changed_order.snapshot["buildings"][1]["sort_order"] == 5
    sede.sort_order = 1
    await db_session.flush()

    sede.code = "SD2"
    await db_session.flush()
    changed_code = await fingerprint()
    assert changed_code.value != baseline.value
    assert changed_code.snapshot["buildings"][1]["code"] == "SD2"
    sede.code = "SD"
    await db_session.flush()

    sede.has_own_grid = False
    await db_session.flush()
    changed_own_grid = await fingerprint()
    assert changed_own_grid.value != baseline.value
    assert changed_own_grid.snapshot["buildings"][1]["has_own_grid"] is False
    sede.has_own_grid = True
    await db_session.flush()

    version.building_id = sede.id
    await db_session.flush()
    changed_grid = await fingerprint()
    assert changed_grid.value != baseline.value
    assert changed_grid.snapshot["grid_versions"][0]["building_id"] == sede.id
    version.building_id = polo.id
    await db_session.flush()
    assert (await fingerprint()).value == baseline.value


async def test_w19_fingerprint_keeps_b1_unversioned_blocks_and_b2_valid_to(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s10-w19-legacy-admin",
        clerk_org_id="s10-w19-legacy-org",
    )
    sede = await _add_building(db_session, seed.organization.id, name="Sede", code="SD")
    await _active_grid(db_session, seed.organization.id, sede.id, [(0, time(8, 30), time(9, 30))])
    await db_session.commit()
    service = SchedulerFingerprintService(db_session)

    async def fingerprint():
        return await service.generation_input_fingerprint(
            seed.organization.id,
            seed.year.id,
            models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
        )

    legacy_ids = set(
        (
            await db_session.scalars(
                select(models.Timeslot.id).where(
                    models.Timeslot.organization_id == seed.organization.id,
                    models.Timeslot.grid_version_id.is_(None),
                )
            )
        ).all()
    )
    baseline = await fingerprint()
    baseline_legacy = [
        row for row in baseline.snapshot["timetable_grid"] if row["grid_version_id"] is None
    ]
    assert {row["id"] for row in baseline_legacy} == legacy_ids
    assert all(row["valid_to"] is None for row in baseline_legacy)

    extra_slot = models.Timeslot(
        organization_id=seed.organization.id,
        day_of_week=0,
        start_time=time(11),
        end_time=time(11, 50),
    )
    db_session.add(extra_slot)
    await db_session.flush()
    changed = await fingerprint()
    assert changed.value != baseline.value
    changed_row = next(
        row for row in changed.snapshot["timetable_grid"] if row["id"] == extra_slot.id
    )
    assert changed_row["grid_version_id"] is None
    assert changed_row["valid_to"] is None

    await _active_grid(
        db_session,
        seed.organization.id,
        sede.id,
        [(1, time(9), time(10))],
        effective_date=date(2027, 2, 1),
    )
    await db_session.flush()
    with_future = await fingerprint()
    assert with_future.value != changed.value
    legacy_after = [
        row for row in with_future.snapshot["timetable_grid"] if row["grid_version_id"] is None
    ]
    assert all(row["valid_to"] is None for row in legacy_after)
    sede_current = [
        row
        for row in with_future.snapshot["timetable_grid"]
        if row["grid_version_id"] is not None and row["valid_from"] == "2026-09-01"
    ]
    assert sede_current and all(row["valid_to"] == "2027-01-31" for row in sede_current)


async def test_w19_fingerprint_computes_valid_to_per_building(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s10-w19-validto-admin",
        clerk_org_id="s10-w19-validto-org",
    )
    polo = await _first_building(db_session, seed.organization.id)
    sede = await _add_building(db_session, seed.organization.id, name="Sede", code="SD")
    polo_version = await _active_grid(
        db_session, seed.organization.id, polo.id, [(0, time(9), time(10))]
    )
    sede_version = await _active_grid(
        db_session, seed.organization.id, sede.id, [(1, time(9), time(10))]
    )
    sede_future = await _active_grid(
        db_session,
        seed.organization.id,
        sede.id,
        [(1, time(10), time(11))],
        effective_date=date(2027, 2, 1),
    )
    await db_session.commit()

    fingerprint = await SchedulerFingerprintService(db_session).generation_input_fingerprint(
        seed.organization.id,
        seed.year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    rows = fingerprint.snapshot["timetable_grid"]
    polo_rows = [row for row in rows if row["grid_version_id"] == polo_version.id]
    sede_rows = [row for row in rows if row["grid_version_id"] == sede_version.id]
    future_rows = [row for row in rows if row["grid_version_id"] == sede_future.id]

    assert polo_rows and all(row["valid_to"] is None for row in polo_rows)
    assert sede_rows and all(row["valid_to"] == "2027-01-31" for row in sede_rows)
    assert future_rows and all(
        row["valid_from"] == "2027-02-01" and row["valid_to"] is None for row in future_rows
    )


async def test_f3_i08_single_building_without_overrides_keeps_legacy_shape(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s10-i08-admin",
        clerk_org_id="s10-i08-org",
    )
    await db_session.commit()

    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )
    snapshot = bundle.snapshot

    assert dict(snapshot.class_building_ids) == {}
    assert snapshot.class_building_days == ()
    assert dict(snapshot.room_building) == {}
    assert dict(snapshot.building_grid) == {}
    assert snapshot.travel_minutes == 30
    assert all(slot.building_id is None for slot in snapshot.grid_slots)
    assert all(period.building_id is None for period in bundle.periods)
    assert bundle.digest == "0eed5724bea7c7b3ea08b56c0a9d6b4878dadfb21ebf9772f850c5304eba5270"


async def test_weekly_availability_counts_an_hour_of_two_buildings_once(db_session):
    seed = await seed_generatable_school(
        db_session, clerk_user_id="s19-union-admin", clerk_org_id="s19-union-org"
    )
    polo = await _first_building(db_session, seed.organization.id)
    sede = await _add_building(db_session, seed.organization.id, name="Sede", code="SD")
    await _active_grid(db_session, seed.organization.id, polo.id, [(0, time(9), time(10))])
    await _active_grid(db_session, seed.organization.id, sede.id, [(0, time(8, 30), time(9, 30))])
    slots = list(
        await db_session.scalars(
            select(models.Timeslot).where(
                models.Timeslot.organization_id == seed.organization.id,
                models.Timeslot.grid_version_id.is_not(None),
            )
        )
    )
    teacher_id = seed.assignment.teacher_id
    db_session.add_all(
        models.Availability(
            organization_id=seed.organization.id,
            teacher_id=teacher_id,
            timeslot_id=slot.id,
            score=2,
        )
        for slot in slots
    )
    await db_session.commit()

    minutes = await _weekly_availability_minutes(
        db_session, seed.organization.id, {teacher_id}, slots
    )

    assert minutes == {teacher_id: 90}
