from datetime import date, time

import pytest
from sqlalchemy import select

from app import models
from app.scheduler.domain.candidate import LunchRule, SchedulingStrategy, UnavailableResource
from app.scheduler.infrastructure.models import (
    SchedulerGroupLessonV1,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
)
from app.scheduler.infrastructure.snapshot import SnapshotConfigurationError, load_snapshot
from tests._support.db_fixtures import create_teacher_profile
from tests._support.scheduler_v1 import (
    MOMENT,
    add_lesson,
    add_version,
    lesson_interval,
    seed_generatable_school,
    set_stability_window,
)

# The seeded grid is Monday and Tuesday; from Tuesday 1 Sep 2026 the next
# fourteen grid days run until Monday 19 Oct 2026.
FOURTEEN_GRID_DAYS = frozenset(
    {
        date(2026, 9, 1),
        date(2026, 9, 7),
        date(2026, 9, 8),
        date(2026, 9, 14),
        date(2026, 9, 15),
        date(2026, 9, 21),
        date(2026, 9, 22),
        date(2026, 9, 28),
        date(2026, 9, 29),
        date(2026, 10, 5),
        date(2026, 10, 6),
        date(2026, 10, 12),
        date(2026, 10, 13),
        date(2026, 10, 19),
    }
)


async def test_first_generation_ignores_the_stability_window(db_session):
    seed = await seed_generatable_school(db_session, clerk_org_id="stability_first")
    await set_stability_window(db_session, seed, 5)
    await db_session.commit()

    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )

    assert bundle.snapshot.protected_dates == frozenset()
    assert bundle.snapshot.active_version_id is None


async def test_adaptive_recovery_keeps_the_stability_window(db_session):
    seed = await seed_generatable_school(db_session, clerk_org_id="stability_repair")
    await set_stability_window(db_session, seed, 5)
    await add_version(db_session, seed, status="ACTIVE")
    await db_session.commit()

    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )

    assert len(bundle.snapshot.protected_dates) == 5


@pytest.mark.parametrize(
    ("has_settings_row", "window_days", "expected_dates"),
    [
        pytest.param(False, None, FOURTEEN_GRID_DAYS, id="no-settings-row"),
        pytest.param(True, None, FOURTEEN_GRID_DAYS, id="null-window"),
        pytest.param(True, 14, FOURTEEN_GRID_DAYS, id="explicit-fourteen"),
        pytest.param(True, 0, frozenset(), id="explicit-zero"),
    ],
)
async def test_unset_stability_window_protects_fourteen_days(
    db_session, has_settings_row, window_days, expected_dates
):
    seed = await seed_generatable_school(db_session, clerk_org_id="stability_default")
    if has_settings_row:
        await set_stability_window(db_session, seed, window_days)
    await add_version(db_session, seed, status="ACTIVE")
    await db_session.commit()

    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )

    assert bundle.snapshot.protected_dates == expected_dates


async def test_complete_generation_with_a_published_version_is_rejected(db_session):
    seed = await seed_generatable_school(db_session, clerk_org_id="incoherent_first")
    await add_version(db_session, seed, status="ACTIVE")
    await db_session.commit()

    with pytest.raises(SnapshotConfigurationError) as error:
        await load_snapshot(
            db_session,
            seed.organization.id,
            strategy=SchedulingStrategy.COMPLETE_GENERATION,
            now_utc=MOMENT,
            school_year_id=seed.year.id,
        )

    assert error.value.code == "ACTIVE_VERSION_PUBLISHED"


async def test_incomplete_lunch_configuration_is_reported(db_session):
    seed = await seed_generatable_school(db_session, clerk_org_id="lunch_incomplete")
    db_session.add(
        models.OrganizationGridSettings(
            organization_id=seed.organization.id,
            lunch_window_start=time(12, 0),
        )
    )
    await db_session.commit()

    with pytest.raises(SnapshotConfigurationError) as error:
        await load_snapshot(
            db_session,
            seed.organization.id,
            strategy=SchedulingStrategy.COMPLETE_GENERATION,
            now_utc=MOMENT,
            school_year_id=seed.year.id,
        )

    assert error.value.code == "LUNCH_CONFIGURATION_INCOMPLETE"


async def test_a_complete_lunch_configuration_becomes_a_rule(db_session):
    seed = await seed_generatable_school(db_session, clerk_org_id="lunch_complete")
    db_session.add(
        models.OrganizationGridSettings(
            organization_id=seed.organization.id,
            lunch_window_start=time(12, 0),
            lunch_window_end=time(14, 0),
            lunch_min_duration_minutes=60,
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

    assert bundle.snapshot.lunch_rule == LunchRule(
        window_start=time(12, 0), window_end=time(14, 0), minimum_minutes=60
    )


ABSENT_DAY = date(2026, 9, 7)


async def _school_with_an_absence(db_session, key: str):
    """Monday 9:00 to 12:50. The teacher misses the lesson of 9:00 and still gives the one of 11:00."""
    seed = await seed_generatable_school(db_session, clerk_org_id=key, module_minutes=300)
    organization_id = seed.organization.id
    seed.year.timezone = "UTC"
    db_session.add_all(
        models.Timeslot(
            organization_id=organization_id,
            day_of_week=0,
            start_time=time(hour),
            end_time=time(hour, 50),
        )
        for hour in (10, 11, 12)
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    rows = []
    for day, hour in ((ABSENT_DAY, 9), (ABSENT_DAY, 11), (date(2026, 9, 14), 9)):
        start, end = lesson_interval(day, hour, 50)
        lesson = await add_lesson(
            db_session,
            seed,
            version,
            stable_key=str(1000 + len(rows)),
            school_date=day,
            start=start,
            end=end,
        )
        rows.append(lesson)
        db_session.add(
            SchedulerLessonSliceV1(
                organization_id=organization_id,
                school_year_id=seed.year.id,
                lesson_id=lesson.id,
                module_id=seed.module.id,
                offset_minutes=0,
                minutes=50,
            )
        )
    db_session.add(
        SchedulerLessonLogV1(
            organization_id=organization_id,
            school_year_id=seed.year.id,
            lesson_id=rows[0].id,
            status="OCCURRENCE",
            logged_by_membership_id=seed.membership.id,
            logged_at=MOMENT,
            created_at=MOMENT,
            updated_at=MOMENT,
        )
    )
    await db_session.flush()
    return seed, version


async def _load_update(db_session, seed):
    return await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )


def _closed_hours(bundle, teacher_id: int) -> set[int]:
    closed = [
        row.period
        for row in bundle.snapshot.unavailable
        if row.resource_type is UnavailableResource.TEACHER and row.resource_id == teacher_id
    ]
    assert {period.school_date for period in closed} <= {ABSENT_DAY}
    return {period.start_local.hour for period in closed}


async def test_a_day_with_an_absence_takes_no_other_lesson_of_that_teacher(db_session):
    """The update filled the lunch of an absent teacher with lessons of other weeks."""
    seed, _version = await _school_with_an_absence(db_session, "absent_day")
    await db_session.commit()

    bundle = await _load_update(db_session, seed)

    # 11:00 stays open: the teacher still gives that lesson.
    assert _closed_hours(bundle, seed.assignment.teacher_id) == {9, 10, 12}


async def test_the_absence_stays_with_the_teacher_who_missed_the_lesson(db_session):
    """After a long absence the school gives the subject to another teacher."""
    seed, _version = await _school_with_an_absence(db_session, "absent_handover")
    absent_id = seed.assignment.teacher_id
    present = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name="Novo professor"
    )
    seed.assignment.teacher_id = present.id
    link = await db_session.scalar(select(models.ClassSubjectLink))
    link.teacher_id = present.id
    await db_session.commit()

    bundle = await _load_update(db_session, seed)

    assert _closed_hours(bundle, absent_id) == {9, 10, 11, 12}
    # Only the hour of the missed lesson, as before: its class is busy too.
    assert _closed_hours(bundle, present.id) == {9}


async def test_a_group_lesson_on_a_day_with_an_absence_keeps_its_hour(db_session):
    seed, version = await _school_with_an_absence(db_session, "absent_group")
    # Outside the window: inside it a published lesson stays whatever the hours say.
    await set_stability_window(db_session, seed, 1)
    group = models.StudentGroup(
        organization_id=seed.organization.id,
        name="Nível de grupo",
        teacher_id=seed.assignment.teacher_id,
        room_id=seed.room.id,
        weekly_minutes=50,
        lessons_per_day=1,
        starts_on=ABSENT_DAY,
        ends_on=ABSENT_DAY,
        class_count=1,
        classes=[
            models.StudentGroupClass(
                organization_id=seed.organization.id,
                class_id=seed.class_.id,
                student_count=5,
                linked=False,
            )
        ],
    )
    db_session.add(group)
    await db_session.flush()
    start, end = lesson_interval(ABSENT_DAY, 12, 50)
    db_session.add(
        SchedulerGroupLessonV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            version_id=version.id,
            group_id=group.id,
            stable_key="group-absence",
            teacher_id=seed.assignment.teacher_id,
            room_id=seed.room.id,
            starts_at=start,
            ends_at=end,
        )
    )
    await db_session.commit()

    bundle = await _load_update(db_session, seed)

    assert [
        (row.period.school_date, row.period.start_local.hour)
        for row in bundle.snapshot.school_rules.group_lessons
    ] == [(ABSENT_DAY, 12)]
