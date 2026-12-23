from datetime import UTC, date, datetime, time

import pytest
from sqlalchemy import select

from app import models
from app.scheduler.domain.candidate import SchedulingStrategy
from app.scheduler.domain.priorities import DEFAULT_LEVELS, SCHOOL_DEFAULT_LEVELS
from app.scheduler.domain.serialization import canonical_json, payload_digest
from app.scheduler.infrastructure.snapshot import load_snapshot
from app.services import room_type_service
from app.services.scheduler_fingerprint_service import (
    SchedulerFingerprintError,
    SchedulerFingerprintService,
)
from tests._support.db_fixtures import create_teacher_profile, get_school_room_type_id
from tests._support.scheduler_v1 import seed_generatable_school


def test_canonical_hash_is_stable_across_mapping_and_set_order():
    first = {"b": {3, 1, 2}, "a": {"date": date(2026, 1, 2), "value": 4}}
    second = {"a": {"value": 4, "date": date(2026, 1, 2)}, "b": {2, 3, 1}}

    assert canonical_json(first) == canonical_json(second)
    assert payload_digest(first) == payload_digest(second)
    assert len(payload_digest(first)) == 64


async def test_generation_input_fingerprint_changes_only_for_canonical_inputs(db_session):
    organization = models.Organization(name="Fingerprint School", plan_status="active")
    db_session.add(organization)
    await db_session.flush()
    await room_type_service.ensure_initial_room_types(db_session, organization.id)
    laboratory_type = await db_session.scalar(
        select(models.SchoolRoomType).where(
            models.SchoolRoomType.organization_id == organization.id,
            models.SchoolRoomType.name == "Laboratório",
        )
    )
    oficina_type = models.SchoolRoomType(
        organization_id=organization.id,
        name="Oficina",
        is_normal=False,
    )
    db_session.add(oficina_type)
    await db_session.flush()
    school_year = models.SchedulerSchoolYear(
        organization_id=organization.id,
        label="2025/2026",
        start_date=date(2025, 9, 1),
        hard_end_date=date(2026, 7, 15),
        timezone="Europe/Lisbon",
    )
    db_session.add(school_year)
    await db_session.flush()
    state = models.SchedulerSchoolYearState(
        organization_id=organization.id,
        school_year_id=school_year.id,
    )
    room = models.Room(
        organization_id=organization.id,
        name="Original name",
        capacity=20,
        room_type_id=laboratory_type.id,
    )
    slot = models.Timeslot(
        organization_id=organization.id,
        day_of_week=1,
        start_time=time(9, 0),
        end_time=time(10, 0),
    )
    db_session.add_all([state, room, slot])
    await db_session.commit()

    service = SchedulerFingerprintService(db_session)
    first = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    room.name = "Display name changed"
    await db_session.flush()
    renamed = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    assert renamed.value == first.value

    room.capacity = 25
    await db_session.flush()
    resized = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    assert resized.value != first.value

    room.room_type_id = oficina_type.id
    await db_session.flush()
    changed_type = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    assert changed_type.value != resized.value
    assert changed_type.snapshot["rooms"] == [
        {"id": room.id, "capacity": 25, "room_type_id": oficina_type.id}
    ]

    oficina_type.name = "Oficina técnica"
    await db_session.flush()
    renamed_type = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    assert renamed_type.value == changed_type.value


async def test_schedule_priorities_change_fingerprint_and_engine_snapshot(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="priority_fingerprint_admin",
        clerk_org_id="priority_fingerprint_org",
        module_minutes=60,
    )
    await db_session.commit()
    service = SchedulerFingerprintService(db_session)
    before = await service.generation_input_snapshot(
        seed.organization.id,
        seed.year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )

    settings = await db_session.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == seed.organization.id
        )
    )
    if settings is None:
        settings = models.OrganizationSettings(organization_id=seed.organization.id)
        db_session.add(settings)
    levels = dict(SCHOOL_DEFAULT_LEVELS)
    levels["class_gaps"] = 3
    settings.schedule_priorities = levels
    await db_session.flush()

    after = await service.generation_input_snapshot(
        seed.organization.id,
        seed.year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    assert before != after
    assert before["schedule_priorities"]["class_gaps"] == DEFAULT_LEVELS["class_gaps"]
    assert after["schedule_priorities"]["class_gaps"] == 3

    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        now_utc=datetime(2026, 9, 1, tzinfo=UTC),
        school_year_id=seed.year.id,
    )
    assert bundle.snapshot.priority_weights.class_gaps == 3


async def test_legacy_stored_finish_early_never_reaches_the_engine(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="priority_legacy_admin",
        clerk_org_id="priority_legacy_org",
        module_minutes=60,
    )
    settings = await db_session.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == seed.organization.id
        )
    )
    if settings is None:
        settings = models.OrganizationSettings(organization_id=seed.organization.id)
        db_session.add(settings)
    settings.schedule_priorities = {**DEFAULT_LEVELS, "finish_early": 0}
    await db_session.commit()

    fingerprint = await SchedulerFingerprintService(db_session).generation_input_snapshot(
        seed.organization.id,
        seed.year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        now_utc=datetime(2026, 9, 1, tzinfo=UTC),
        school_year_id=seed.year.id,
    )

    assert fingerprint["schedule_priorities"]["finish_early"] == 4
    assert bundle.snapshot.priority_weights.finish_early == 4


async def test_strategy_changes_snapshot_without_retired_active_schedule(db_session):
    organization = models.Organization(name="Strategy Fingerprint", plan_status="active")
    db_session.add(organization)
    await db_session.flush()
    school_year = models.SchedulerSchoolYear(
        organization_id=organization.id,
        label="2025/2026",
        start_date=date(2025, 9, 1),
        hard_end_date=date(2026, 7, 15),
        timezone="Europe/Lisbon",
    )
    db_session.add(school_year)
    await db_session.flush()
    db_session.add(
        models.SchedulerSchoolYearState(
            organization_id=organization.id,
            school_year_id=school_year.id,
        )
    )
    await db_session.commit()

    service = SchedulerFingerprintService(db_session)
    complete = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    adaptive = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.ADAPTIVE_REPAIR,
    )

    assert "active_schedule" not in complete.snapshot
    assert "active_schedule" not in adaptive.snapshot
    assert adaptive.value != complete.value


async def test_recreated_semantically_identical_calendar_event_keeps_fingerprint(db_session):
    organization = models.Organization(name="Calendar Fingerprint", plan_status="active")
    db_session.add(organization)
    await db_session.flush()
    school_year = models.SchedulerSchoolYear(
        organization_id=organization.id,
        label="2025/2026",
        start_date=date(2025, 9, 1),
        hard_end_date=date(2026, 7, 15),
        timezone="Europe/Lisbon",
    )
    db_session.add(school_year)
    await db_session.flush()
    db_session.add(
        models.SchedulerSchoolYearState(
            organization_id=organization.id,
            school_year_id=school_year.id,
        )
    )
    first_event = models.SchoolCalendarEvent(
        organization_id=organization.id,
        name="Display label one",
        start_date=date(2025, 12, 25),
        end_date=date(2025, 12, 25),
        event_type=models.CalendarEventType.national_holiday,
        source=models.CalendarEventSource.auto,
    )
    db_session.add(first_event)
    await db_session.commit()
    service = SchedulerFingerprintService(db_session)
    first = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )

    await db_session.delete(first_event)
    await db_session.flush()
    db_session.add(
        models.SchoolCalendarEvent(
            organization_id=organization.id,
            name="Different display label",
            start_date=date(2025, 12, 25),
            end_date=date(2025, 12, 25),
            event_type=models.CalendarEventType.national_holiday,
            source=models.CalendarEventSource.auto,
        )
    )
    await db_session.flush()
    recreated = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )

    assert recreated.value == first.value


async def test_repair_policy_snapshot_uses_school_local_date_and_allows_zero(db_session):
    organization = models.Organization(name="Policy Snapshot", plan_status="active")
    db_session.add(organization)
    await db_session.flush()
    school_year = models.SchedulerSchoolYear(
        organization_id=organization.id,
        label="2025/2026",
        start_date=date(2025, 9, 1),
        hard_end_date=date(2026, 7, 15),
        timezone="Europe/Lisbon",
    )
    settings = models.OrganizationSettings(
        organization_id=organization.id,
        school_start_date=school_year.start_date,
        school_hard_end_date=school_year.hard_end_date,
        repair_stability_window_days=0,
    )
    db_session.add_all([school_year, settings])
    await db_session.commit()

    result = await SchedulerFingerprintService(db_session).repair_policy_snapshot(
        organization.id,
        school_year.id,
        now=datetime(2026, 6, 1, 23, 30, tzinfo=UTC),
    )

    assert result.editable_start_date == date(2026, 6, 2)
    assert result.snapshot == {
        "editable_start_date": "2026-06-02",
        "grid_days": [],
        "repair_stability_window_days": 0,
        "school_timezone": "Europe/Lisbon",
        "school_today": "2026-06-02",
    }
    assert result.value == payload_digest(result.snapshot)

    settings.repair_stability_window_days = -1
    await db_session.flush()
    with pytest.raises(SchedulerFingerprintError, match="cannot be negative"):
        await SchedulerFingerprintService(db_session).repair_policy_snapshot(
            organization.id,
            school_year.id,
            now=datetime(2026, 6, 1, 23, 30, tzinfo=UTC),
        )


async def test_repair_policy_change_has_separate_hash_from_generation_inputs(db_session):
    organization = models.Organization(name="Policy Separation", plan_status="active")
    db_session.add(organization)
    await db_session.flush()
    school_year = models.SchedulerSchoolYear(
        organization_id=organization.id,
        label="2025/2026",
        start_date=date(2025, 9, 1),
        hard_end_date=date(2026, 7, 15),
        timezone="Europe/Lisbon",
    )
    db_session.add(school_year)
    await db_session.flush()
    state = models.SchedulerSchoolYearState(
        organization_id=organization.id,
        school_year_id=school_year.id,
    )
    settings = models.OrganizationSettings(
        organization_id=organization.id,
        school_start_date=school_year.start_date,
        school_hard_end_date=school_year.hard_end_date,
        repair_stability_window_days=7,
    )
    db_session.add_all(
        [
            state,
            settings,
            models.Timeslot(
                organization_id=organization.id,
                day_of_week=0,
                start_time=time(9, 0),
                end_time=time(10, 0),
            ),
        ]
    )
    await db_session.commit()
    service = SchedulerFingerprintService(db_session)
    instant = datetime(2026, 1, 5, 12, tzinfo=UTC)

    generation_before = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.ADAPTIVE_REPAIR,
    )
    policy_before = await service.repair_policy_snapshot(
        organization.id, school_year.id, now=instant
    )
    settings.repair_stability_window_days = 14
    await db_session.flush()
    generation_after = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.ADAPTIVE_REPAIR,
    )
    policy_after = await service.repair_policy_snapshot(
        organization.id, school_year.id, now=instant
    )

    assert generation_after.value == generation_before.value
    assert policy_after.value != policy_before.value
    assert policy_before.editable_start_date == date(2026, 2, 23)
    assert policy_after.editable_start_date == date(2026, 4, 13)
    assert state.scheduler_state_version == 0


async def test_repair_policy_counts_grid_days_and_ignores_calendar_events(db_session):
    organization = models.Organization(name="Grid Policy", plan_status="active")
    db_session.add(organization)
    await db_session.flush()
    school_year = models.SchedulerSchoolYear(
        organization_id=organization.id,
        label="2025/2026",
        start_date=date(2025, 9, 1),
        hard_end_date=date(2026, 7, 15),
        timezone="Europe/Lisbon",
    )
    settings = models.OrganizationSettings(
        organization_id=organization.id,
        school_start_date=school_year.start_date,
        school_hard_end_date=school_year.hard_end_date,
        repair_stability_window_days=2,
    )
    db_session.add_all(
        [
            school_year,
            settings,
            models.Timeslot(
                organization_id=organization.id,
                day_of_week=0,
                start_time=time(9, 0),
                end_time=time(10, 0),
            ),
            models.SchoolCalendarEvent(
                organization_id=organization.id,
                name="Feriado na segunda",
                start_date=date(2026, 1, 12),
                end_date=date(2026, 1, 12),
                event_type=models.CalendarEventType.national_holiday,
                source=models.CalendarEventSource.auto,
            ),
        ]
    )
    await db_session.commit()
    service = SchedulerFingerprintService(db_session)
    instant = datetime(2026, 1, 5, 12, tzinfo=UTC)

    policy = await service.repair_policy_snapshot(organization.id, school_year.id, now=instant)

    assert policy.snapshot["grid_days"] == [0]
    assert policy.editable_start_date == date(2026, 1, 19)

    db_session.add(
        models.Timeslot(
            organization_id=organization.id,
            day_of_week=1,
            start_time=time(9, 0),
            end_time=time(10, 0),
        )
    )
    await db_session.commit()
    changed = await service.repair_policy_snapshot(organization.id, school_year.id, now=instant)

    assert changed.snapshot["grid_days"] == [0, 1]
    assert changed.value != policy.value
    assert changed.editable_start_date == date(2026, 1, 12)


async def test_class_subject_requirements_include_scheduler_inputs_and_ignore_other_year_events(
    db_session,
):
    organization = models.Organization(name="Canonical Inputs", plan_status="active")
    db_session.add(organization)
    await db_session.flush()
    await room_type_service.ensure_initial_room_types(db_session, organization.id)
    laboratory_type = await db_session.scalar(
        select(models.SchoolRoomType).where(
            models.SchoolRoomType.organization_id == organization.id,
            models.SchoolRoomType.name == "Laboratório",
        )
    )
    oficina_type = models.SchoolRoomType(
        organization_id=organization.id,
        name="Oficina",
        is_normal=False,
    )
    db_session.add(oficina_type)
    await db_session.flush()
    school_year = models.SchedulerSchoolYear(
        organization_id=organization.id,
        label="2025/2026",
        start_date=date(2025, 9, 1),
        hard_end_date=date(2026, 7, 15),
        timezone="Europe/Lisbon",
    )
    course = models.Course(
        organization_id=organization.id,
        name="Canonical Course",
        abbreviation="LEG",
    )
    subject = models.Subject(
        organization_id=organization.id,
        name="Canonical Subject",
        room_type_id=laboratory_type.id,
    )
    teacher = await create_teacher_profile(
        db_session,
        organization_id=organization.id,
        name="Canonical Teacher",
    )
    slot = models.Timeslot(
        organization_id=organization.id,
        day_of_week=1,
        start_time=time(9, 0),
        end_time=time(10, 0),
    )
    db_session.add_all([school_year, course, subject, slot])
    await db_session.flush()
    state = models.SchedulerSchoolYearState(
        organization_id=organization.id,
        school_year_id=school_year.id,
    )
    class_ = models.Class(
        organization_id=organization.id,
        name="Canonical Class",
        size=20,
        start_year=2025,
        end_year=2026,
        grade_level=10,
        course_id=course.id,
    )
    module = models.Module(
        organization_id=organization.id,
        subject_id=subject.id,
        name="Canonical Module",
        code="LM1",
        hours_total=10,
        order=1,
    )
    db_session.add_all([state, class_, module])
    await db_session.flush()
    assignment = models.ClassSubjectLink(
        organization_id=organization.id,
        class_id=class_.id,
        subject_id=subject.id,
        grade_level=class_.grade_level,
        teacher_id=teacher.id,
    )
    availability = models.Availability(
        organization_id=organization.id,
        teacher_id=teacher.id,
        timeslot_id=slot.id,
        score=2,
    )
    old_event = models.SchoolCalendarEvent(
        organization_id=organization.id,
        name="Old holiday",
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 1),
        event_type=models.CalendarEventType.national_holiday,
        source=models.CalendarEventSource.auto,
    )
    db_session.add_all([assignment, availability, old_event])
    await db_session.commit()

    service = SchedulerFingerprintService(db_session)
    first = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    assert first.snapshot["subjects"] == [{"id": subject.id, "room_type_id": laboratory_type.id}]
    assert first.snapshot["class_subject_requirements"] == [
        {
            "class_id": class_.id,
            "subject_id": subject.id,
            "grade_level": class_.grade_level,
            "teacher_id": teacher.id,
        }
    ]
    assert first.snapshot["module_accounting"][0]["id"] == module.id
    assert first.snapshot["teacher_availability"] == [
        {"teacher_id": teacher.id, "timeslot_id": slot.id, "score": 2, "week": 1}
    ]
    assert first.snapshot["calendar_events"] == []

    subject.room_type_id = oficina_type.id
    await db_session.flush()
    changed_type = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    assert changed_type.value != first.value
    assert changed_type.snapshot["subjects"] == [
        {"id": subject.id, "room_type_id": oficina_type.id}
    ]

    oficina_type.name = "Oficina técnica"
    await db_session.flush()
    renamed_type = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    assert renamed_type.value == changed_type.value

    old_event.start_date = date(2024, 2, 1)
    old_event.end_date = date(2024, 2, 1)
    await db_session.flush()
    after_irrelevant_event = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    assert after_irrelevant_event.value == renamed_type.value


async def test_fingerprint_tracks_class_availability_and_ignores_archived_classes(db_session):
    organization = models.Organization(name="Class Availability Fingerprint", plan_status="active")
    db_session.add(organization)
    await db_session.flush()
    school_year = models.SchedulerSchoolYear(
        organization_id=organization.id,
        label="2025/2026",
        start_date=date(2025, 9, 1),
        hard_end_date=date(2026, 7, 15),
        timezone="Europe/Lisbon",
    )
    db_session.add(school_year)
    await db_session.flush()
    db_session.add(
        models.SchedulerSchoolYearState(
            organization_id=organization.id,
            school_year_id=school_year.id,
        )
    )
    course = models.Course(
        organization_id=organization.id, name="Fingerprint Course", abbreviation="FPC"
    )
    slot = models.Timeslot(
        organization_id=organization.id,
        day_of_week=1,
        start_time=time(9, 0),
        end_time=time(10, 0),
    )
    db_session.add_all([course, slot])
    await db_session.flush()
    class_ = models.Class(
        organization_id=organization.id,
        name="Fingerprint Class",
        size=20,
        start_year=2025,
        end_year=2026,
        grade_level=10,
        course_id=course.id,
    )
    db_session.add(class_)
    await db_session.flush()
    row = models.ClassAvailability(
        organization_id=organization.id,
        class_id=class_.id,
        timeslot_id=slot.id,
        score=2,
    )
    db_session.add(row)
    await db_session.flush()

    service = SchedulerFingerprintService(db_session)

    async def fingerprint():
        return await service.generation_input_fingerprint(
            organization.id,
            school_year.id,
            models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
        )

    first = await fingerprint()
    assert first.snapshot["class_availability"] == [
        {
            "class_id": class_.id,
            "timeslot_id": slot.id,
            "score": 2,
        }
    ]

    row.score = 0
    await db_session.flush()
    changed = await fingerprint()
    assert changed.value != first.value
    assert changed.snapshot["class_availability"][0]["score"] == 0

    class_.is_archived = True
    await db_session.flush()
    archived = await fingerprint()
    assert archived.snapshot["class_availability"] == []
    assert archived.value != changed.value


async def test_generation_input_snapshot_tracks_the_class_subject_module_selection(db_session):
    organization = models.Organization(name="Selection Fingerprint", plan_status="active")
    db_session.add(organization)
    await db_session.flush()
    await room_type_service.ensure_initial_room_types(db_session, organization.id)
    school_year = models.SchedulerSchoolYear(
        organization_id=organization.id,
        label="2025/2026",
        start_date=date(2025, 9, 1),
        hard_end_date=date(2026, 7, 15),
        timezone="Europe/Lisbon",
    )
    course = models.Course(
        organization_id=organization.id,
        name="Selection Course",
        abbreviation="SEL",
    )
    subject = models.Subject(
        organization_id=organization.id,
        name="Selection Subject",
        room_type_id=await get_school_room_type_id(db_session, organization.id, "Normal"),
    )
    db_session.add_all([school_year, course, subject])
    await db_session.flush()
    state = models.SchedulerSchoolYearState(
        organization_id=organization.id,
        school_year_id=school_year.id,
    )
    class_ = models.Class(
        organization_id=organization.id,
        name="Selection Class",
        size=20,
        start_year=2025,
        end_year=2026,
        grade_level=10,
        course_id=course.id,
    )
    module_one = models.Module(
        organization_id=organization.id,
        subject_id=subject.id,
        name="Selection Module One",
        required_minutes=60,
        order=1,
    )
    module_two = models.Module(
        organization_id=organization.id,
        subject_id=subject.id,
        name="Selection Module Two",
        required_minutes=60,
        order=2,
    )
    db_session.add_all([state, class_, module_one, module_two])
    await db_session.flush()
    link = models.ClassSubjectLink(
        organization_id=organization.id,
        class_id=class_.id,
        subject_id=subject.id,
        grade_level=class_.grade_level,
        teacher_id=None,
    )
    db_session.add(link)
    await db_session.flush()
    await db_session.execute(
        models.class_subject_module.insert().values(
            organization_id=organization.id,
            class_subject_link_id=link.id,
            module_id=module_one.id,
        )
    )
    await db_session.commit()

    service = SchedulerFingerprintService(db_session)
    first = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    assert first.snapshot["class_subject_modules"] == [
        {
            "class_id": class_.id,
            "subject_id": subject.id,
            "grade_level": class_.grade_level,
            "module_id": module_one.id,
        }
    ]

    await db_session.execute(
        models.class_subject_module.insert().values(
            organization_id=organization.id,
            class_subject_link_id=link.id,
            module_id=module_two.id,
        )
    )
    await db_session.commit()
    second = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )

    assert second.value != first.value
    assert second.snapshot["class_subject_modules"] == [
        {
            "class_id": class_.id,
            "subject_id": subject.id,
            "grade_level": class_.grade_level,
            "module_id": module_one.id,
        },
        {
            "class_id": class_.id,
            "subject_id": subject.id,
            "grade_level": class_.grade_level,
            "module_id": module_two.id,
        },
    ]


async def test_fingerprint_adds_joint_groups_only_when_present(db_session):
    organization = models.Organization(name="Joint Fingerprint", plan_status="active")
    db_session.add(organization)
    await db_session.flush()
    await room_type_service.ensure_initial_room_types(db_session, organization.id)
    school_year = models.SchedulerSchoolYear(
        organization_id=organization.id,
        label="2025/2026",
        start_date=date(2025, 9, 1),
        hard_end_date=date(2026, 7, 15),
        timezone="Europe/Lisbon",
    )
    course = models.Course(organization_id=organization.id, name="CJ", abbreviation="CJ")
    subject = models.Subject(
        organization_id=organization.id,
        name="Português",
        room_type_id=await get_school_room_type_id(db_session, organization.id, "Normal"),
    )
    db_session.add_all([school_year, course, subject])
    await db_session.flush()
    db_session.add(
        models.SchedulerSchoolYearState(
            organization_id=organization.id,
            school_year_id=school_year.id,
        )
    )
    teacher = await create_teacher_profile(
        db_session, organization_id=organization.id, subject_ids=[subject.id]
    )
    module = models.Module(
        organization_id=organization.id,
        subject_id=subject.id,
        name="M1",
        required_minutes=60,
        order=0,
    )
    second_module = models.Module(
        organization_id=organization.id,
        subject_id=subject.id,
        name="M2",
        required_minutes=60,
        order=1,
    )
    db_session.add_all([module, second_module])
    await db_session.flush()
    links = []
    for index in range(2):
        class_ = models.Class(
            organization_id=organization.id,
            course_id=course.id,
            name=f"Turma {index}",
            size=18,
            grade_level=10,
            start_year=2025,
            end_year=2028,
        )
        db_session.add(class_)
        await db_session.flush()
        link = models.ClassSubjectLink(
            organization_id=organization.id,
            class_id=class_.id,
            subject_id=subject.id,
            grade_level=10,
            teacher_id=teacher.id,
        )
        db_session.add(link)
        await db_session.flush()
        await db_session.execute(
            models.class_subject_module.insert().values(
                [
                    {
                        "organization_id": organization.id,
                        "class_subject_link_id": link.id,
                        "module_id": module.id,
                    },
                    {
                        "organization_id": organization.id,
                        "class_subject_link_id": link.id,
                        "module_id": second_module.id,
                    },
                ]
            )
        )
        links.append(link)
    await db_session.commit()

    service = SchedulerFingerprintService(db_session)
    without_group = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    assert "joint_lesson_groups" not in without_group.snapshot

    group = models.JointLessonGroup(organization_id=organization.id, subject_id=subject.id)
    db_session.add(group)
    await db_session.flush()
    await db_session.execute(
        models.joint_lesson_group_member.insert().values(
            [
                {
                    "organization_id": organization.id,
                    "group_id": group.id,
                    "class_subject_link_id": link.id,
                }
                for link in links
            ]
        )
    )
    await db_session.execute(
        models.joint_lesson_group_module.insert().values(
            organization_id=organization.id, group_id=group.id, module_id=module.id
        )
    )
    await db_session.flush()

    with_group = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    assert with_group.snapshot["joint_lesson_groups"] == [
        {
            "subject_id": subject.id,
            "class_ids": sorted(link.class_id for link in links),
            "module_ids": [module.id],
        }
    ]
    assert with_group.value != without_group.value

    await db_session.execute(
        models.joint_lesson_group_module.insert().values(
            organization_id=organization.id, group_id=group.id, module_id=second_module.id
        )
    )
    await db_session.flush()
    changed = await service.generation_input_fingerprint(
        organization.id,
        school_year.id,
        models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    assert changed.value != with_group.value


async def test_class_home_room_enters_the_fingerprint_only_when_set(db_session):
    """❌ R10/I07: a sala da turma muda o fingerprint; Automática volta ao digest anterior."""
    organization = models.Organization(name="Home Room Fingerprint", plan_status="active")
    db_session.add(organization)
    await db_session.flush()
    await room_type_service.ensure_initial_room_types(db_session, organization.id)
    school_year = models.SchedulerSchoolYear(
        organization_id=organization.id,
        label="2025/2026",
        start_date=date(2025, 9, 1),
        hard_end_date=date(2026, 7, 15),
        timezone="Europe/Lisbon",
    )
    db_session.add(school_year)
    await db_session.flush()
    db_session.add(
        models.SchedulerSchoolYearState(
            organization_id=organization.id,
            school_year_id=school_year.id,
        )
    )
    course = models.Course(
        organization_id=organization.id, name="Home Room Course", abbreviation="HRC"
    )
    db_session.add(course)
    await db_session.flush()
    class_ = models.Class(
        organization_id=organization.id,
        name="Home Room Class",
        size=20,
        start_year=2025,
        end_year=2026,
        grade_level=10,
        course_id=course.id,
    )
    room = models.Room(
        organization_id=organization.id,
        name="Sala da turma",
        capacity=30,
        room_type_id=await get_school_room_type_id(db_session, organization.id, "Normal"),
    )
    db_session.add_all([class_, room])
    await db_session.flush()

    service = SchedulerFingerprintService(db_session)

    async def fingerprint():
        return await service.generation_input_fingerprint(
            organization.id,
            school_year.id,
            models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
        )

    automatic = await fingerprint()
    assert "home_room_id" not in automatic.snapshot["classes"][0]

    class_.home_room_id = room.id
    await db_session.flush()
    with_room = await fingerprint()
    assert with_room.value != automatic.value
    assert with_room.snapshot["classes"][0]["home_room_id"] == room.id

    class_.home_room_id = None
    await db_session.flush()
    back_to_automatic = await fingerprint()
    assert back_to_automatic.value == automatic.value


async def test_room_equipment_courses_and_rules_change_the_fingerprint_only_when_present(
    db_session,
):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="room_equipment_fp",
        clerk_org_id="room_equipment_fp_org",
    )
    await db_session.commit()
    service = SchedulerFingerprintService(db_session)

    async def fingerprint():
        return await service.generation_input_fingerprint(
            seed.organization.id,
            seed.year.id,
            models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
        )

    base = await fingerprint()
    assert base.value == "35bf94464d6b4f89b1bce6498181de6d0bde3a5c0af83fa6db19bfffde1b08d7"
    assert "computers" not in base.snapshot["rooms"][0]
    assert "requires_computers" not in base.snapshot["subjects"][0]
    assert "room_courses" not in base.snapshot

    seed.room.computers = 1
    await db_session.flush()
    with_computers = await fingerprint()
    assert with_computers.value != base.value
    assert with_computers.snapshot["rooms"][0]["computers"] == 1
    seed.room.computers = 0
    await db_session.flush()
    assert (await fingerprint()).value == base.value

    seed.subject.requires_computers = True
    await db_session.flush()
    with_computers_required = await fingerprint()
    assert with_computers_required.value != base.value
    assert with_computers_required.snapshot["subjects"][0]["requires_computers"] is True
    seed.subject.requires_computers = False
    await db_session.flush()
    assert (await fingerprint()).value == base.value

    link = models.RoomCourse(
        organization_id=seed.organization.id,
        room_id=seed.room.id,
        course_id=seed.course.id,
    )
    db_session.add(link)
    await db_session.flush()
    with_course = await fingerprint()
    assert with_course.value != base.value
    assert with_course.snapshot["room_courses"] == [
        {"room_id": seed.room.id, "course_id": seed.course.id}
    ]
    await db_session.delete(link)
    await db_session.flush()
    assert (await fingerprint()).value == base.value

    rule = models.SchoolRule(
        organization_id=seed.organization.id,
        kind="ROOM_REQUIRED",
        strength="HARD",
        target_count=1,
        targets=[
            models.SchoolRuleTarget(
                organization_id=seed.organization.id,
                room_id=seed.room.id,
            )
        ],
    )
    db_session.add(rule)
    await db_session.flush()
    with_rule = await fingerprint()
    assert with_rule.value != base.value
    assert "school_rules" in with_rule.snapshot
    rule.status = "OFF"
    await db_session.flush()
    assert (await fingerprint()).value == base.value


async def test_technological_mark_changes_the_fingerprint_only_with_a_technological_room_rule(
    db_session,
):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="technological_fp",
        clerk_org_id="technological_fp_org",
    )
    await db_session.commit()
    service = SchedulerFingerprintService(db_session)

    async def fingerprint():
        return await service.generation_input_fingerprint(
            seed.organization.id,
            seed.year.id,
            models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
        )

    base = await fingerprint()
    seed.subject.is_technological = True
    await db_session.flush()

    without_rule = await fingerprint()
    assert without_rule.value == base.value
    assert "is_technological" not in without_rule.snapshot["subjects"][0]

    rule = models.SchoolRule(
        organization_id=seed.organization.id,
        kind="ROOM_REQUIRED",
        strength="HARD",
        target_count=1,
        targets=[
            models.SchoolRuleTarget(
                organization_id=seed.organization.id,
                room_id=seed.room.id,
            )
        ],
        params={"technological_only": True},
    )
    db_session.add(rule)
    await db_session.flush()

    with_rule = await fingerprint()
    assert with_rule.value != base.value
    assert with_rule.snapshot["subjects"][0]["is_technological"] is True

    seed.subject.is_technological = False
    await db_session.flush()
    changed_mark = await fingerprint()
    assert changed_mark.value != with_rule.value
    assert "is_technological" not in changed_mark.snapshot["subjects"][0]

    rule.status = "OFF"
    seed.subject.is_technological = True
    await db_session.flush()
    assert (await fingerprint()).value == base.value
