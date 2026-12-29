"""Protection of the published days (Phase 6, step 4a: W08, F6-R04/R29/R30/R32/R57, I09)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest
from manual_edit_support import (
    NOW,
    URL,
    after,
    frozen_clock,  # noqa: F401
    seed_school,
    shown,
    slot,
)
from sqlalchemy import select, update
from test_planned_credit import _log
from test_planned_credit_engine import _last_hour_school

from app import models, schemas
from app.scheduler.domain.calendar import grid_dates
from app.scheduler.domain.candidate import SchedulingStrategy
from app.scheduler.domain.serialization import payload_digest
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure import publication
from app.scheduler.infrastructure.models import SchedulerLessonV1, SchedulerVersionV1
from app.scheduler.infrastructure.snapshot import load_snapshot
from app.scheduler.infrastructure.substitute_facts import load_school_facts
from app.services import grid_change_service, grid_version_service
from app.services.scheduler_fingerprint_service import SchedulerFingerprintService
from tests._support.scheduler_v1 import add_version, seed_generatable_school

pytestmark = pytest.mark.postgresql

TODAY = date(2026, 9, 21)
MOMENT = datetime(2026, 9, 21, 8, tzinfo=UTC)
WEEK = set(range(5))


async def _working_week_seed(
    db_session,
    prefix: str,
    *,
    enabled: bool = True,
    published_until: date | None = None,
    window_days: int = 14,
    with_version: bool = True,
):
    seed = await seed_generatable_school(
        db_session, clerk_user_id=f"{prefix}_admin", clerk_org_id=prefix
    )
    for day_of_week in (2, 3, 4):
        db_session.add(
            models.Timeslot(
                organization_id=seed.organization.id,
                day_of_week=day_of_week,
                start_time=time(9, 0),
                end_time=time(9, 50),
            )
        )
    settings = models.OrganizationSettings(
        organization_id=seed.organization.id,
        school_start_date=date(2026, 9, 1),
        school_hard_end_date=date(2027, 7, 31),
        repair_stability_window_days=window_days,
        publish_by_periods_enabled=enabled,
    )
    db_session.add(settings)
    version = None
    if with_version:
        version = await add_version(db_session, seed, status="ACTIVE")
        seed.state.active_schedule_version_id = str(version.id)
    seed.state.published_until = published_until
    await db_session.commit()
    return seed, settings, version


async def test_f6_r04_protected_dates_takes_union_of_window_and_published_period(db_session):
    published_until = date(2026, 10, 16)
    seed, settings, _version = await _working_week_seed(
        db_session,
        "pub_r04_four_weeks",
        published_until=published_until,
        window_days=14,
    )

    async def protected():
        bundle = await load_snapshot(
            db_session,
            seed.organization.id,
            strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
            now_utc=MOMENT,
            school_year_id=seed.year.id,
        )
        return bundle.snapshot.protected_dates

    twenty = frozenset(grid_dates(TODAY, date(2026, 10, 16), WEEK))
    twenty_five = frozenset(grid_dates(TODAY, date(2026, 10, 23), WEEK))
    fourteen = frozenset(grid_dates(TODAY, date(2026, 10, 8), WEEK))
    assert (len(twenty), len(twenty_five), len(fourteen)) == (20, 25, 14)

    assert await protected() == twenty

    settings.repair_stability_window_days = 25
    await db_session.flush()
    assert await protected() == twenty_five

    settings.repair_stability_window_days = 14
    settings.publish_by_periods_enabled = False
    await db_session.flush()
    assert await protected() == fourteen

    seed_without, _settings, _none = await _working_week_seed(
        db_session,
        "pub_r04_no_schedule",
        published_until=published_until,
        window_days=14,
        with_version=False,
    )
    year_dates = grid_dates(date(2026, 9, 1), date(2026, 10, 31), WEEK)
    assert (
        await publication.published_dates(
            db_session, seed_without.organization.id, year_dates=year_dates
        )
        == frozenset()
    )
    first = await load_snapshot(
        db_session,
        seed_without.organization.id,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        now_utc=MOMENT,
        school_year_id=seed_without.year.id,
    )
    assert first.snapshot.protected_dates == frozenset()


async def _r29_school(db_session, prefix: str):
    """A substitute subject whose only hour is in a published day outside the window."""
    seed, version, absent, extra, teacher, _module, _substitute = await _last_hour_school(
        db_session, prefix=prefix
    )
    published_day = date(2026, 11, 10)
    start = datetime.combine(published_day, time(10), tzinfo=UTC)
    extra.school_date = published_day
    extra.starts_at = start
    extra.ends_at = start + timedelta(hours=1)
    await db_session.execute(
        update(models.OrganizationSettings)
        .where(models.OrganizationSettings.organization_id == seed.organization.id)
        .values(publish_by_periods_enabled=True, repair_stability_window_days=14)
    )
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.published_until = date(2026, 11, 30)
    await db_session.commit()
    return seed, version, absent, extra, teacher


async def test_f6_r29_substitute_booked_minutes_includes_published_days(db_session):
    seed, version, absent, _extra, teacher = await _r29_school(db_session, "f6_r29")
    occurrence = await _log(db_session, absent.id)
    now = absent.starts_at - timedelta(hours=1)
    item = await occurrences_v1.get_occurrence(db_session, seed.organization.id, occurrence.id, now)

    async def suggested() -> list[int]:
        rows, _facts = await occurrences_v1.rank_substitutes(
            db_session,
            seed.organization.id,
            item,
            seed.year,
            version,
            await load_school_facts(db_session, seed.organization.id),
            now,
        )
        return [row["teacher_id"] for row in rows if row["subject_name"] == "Inglês"]

    assert await suggested() == []

    await db_session.execute(
        update(models.OrganizationSettings)
        .where(models.OrganizationSettings.organization_id == seed.organization.id)
        .values(publish_by_periods_enabled=False)
    )
    await db_session.commit()
    assert await suggested() == [teacher.id]


async def test_f6_r30_grid_change_starts_after_published_period(db_session, monkeypatch):
    seed, _settings, _version = await _working_week_seed(
        db_session,
        "pub_r30",
        published_until=date(2027, 3, 7),
        window_days=0,
        with_version=False,
    )

    async def school_today(_db, _organization_id):
        return date(2027, 3, 1)

    monkeypatch.setattr(grid_version_service, "school_today", school_today)
    payload = schemas.TimeslotBulkCreate(
        start_time="09:00",
        end_time="10:50",
        slot_duration_minutes=50,
        break_duration_minutes=10,
        break_overrides=[],
        days_of_week=[0, 1],
    )
    analysis = await grid_change_service.analyze_grid_change(
        db_session, seed.organization.id, payload
    )

    assert analysis.first_editable_date == date(2027, 3, 8)


def _creation(assignment, day: date, hour: int, room_id: int) -> dict:
    return {"assignment_id": assignment.id, **slot(day, hour, room_id)}


async def test_f6_r32_manual_edits_in_published_period_survive_generation(
    db_session, async_client, monkeypatch
):
    school = await seed_school(db_session, "pub_r32", modules=(240,))
    first = await school.lesson(1, after(14), 9)
    await school.lesson(2, after(15), 9)
    await school.lesson(3, after(16), 9)
    removed = await school.lesson(4, after(17), 9)
    await school.publish()
    room = school.seed.room.id
    db_session.add(
        models.OrganizationSettings(
            organization_id=school.seed.organization.id,
            school_start_date=date(2026, 9, 1),
            school_hard_end_date=date(2027, 7, 31),
            publish_by_periods_enabled=True,
            repair_stability_window_days=14,
        )
    )
    school.seed.state.published_until = date(2026, 11, 30)
    await db_session.commit()

    response = await async_client.post(f"{URL}/remove", json=shown(removed), headers=school.headers)
    assert response.status_code == 200, response.text
    response = await async_client.post(
        f"{URL}/create",
        json=_creation(school.seed.assignment, after(18), 10, room),
        headers=school.headers,
    )
    assert response.status_code == 201, response.text
    response = await async_client.post(
        f"{URL}/move",
        json=shown(first, **slot(after(18), 9, room)),
        headers=school.headers,
    )
    assert response.status_code == 200, response.text
    await db_session.commit()

    bundle = await load_snapshot(
        db_session,
        school.seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=NOW,
        school_year_id=school.seed.year.id,
    )
    assert sorted(
        (row.period.school_date, row.period.start_local.hour)
        for row in bundle.snapshot.protected_lessons
    ) == [
        (after(15), 9),
        (after(16), 9),
        (after(18), 9),
        (after(18), 10),
    ]

    from tests._support.scheduler_v1 import run_generation

    await run_generation(db_session, monkeypatch, school.seed, key="f6-r32", now=NOW)

    school.version = await db_session.get(
        SchedulerVersionV1, int(school.seed.state.active_schedule_version_id)
    )
    rows = (
        await db_session.scalars(
            select(SchedulerLessonV1)
            .where(SchedulerLessonV1.version_id == school.version.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    placed = sorted(
        (row.school_date, row.starts_at.astimezone(UTC).hour, row.room_id) for row in rows
    )
    assert placed == [
        (after(15), 9, room),
        (after(16), 9, room),
        (after(18), 9, room),
        (after(18), 10, room),
    ]


async def test_f6_r57_dst_boundary_28_march_lisbon(db_session):
    seed = await seed_generatable_school(db_session, clerk_org_id="pub_r57")
    seed.year.start_date = date(2027, 3, 1)
    for day_of_week in range(2, 7):
        db_session.add(
            models.Timeslot(
                organization_id=seed.organization.id,
                day_of_week=day_of_week,
                start_time=time(9, 0),
                end_time=time(9, 50),
            )
        )
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            school_start_date=date(2027, 3, 1),
            school_hard_end_date=date(2027, 7, 31),
            repair_stability_window_days=0,
            publish_by_periods_enabled=True,
        )
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.published_until = date(2027, 3, 28)
    await db_session.commit()

    visible = await publication.visible_until(db_session, seed.organization.id)
    assert (visible.enabled, visible.published_until) == (True, date(2027, 3, 28))
    assert visible.includes(date(2027, 3, 28)) is True
    assert visible.includes(date(2027, 3, 29)) is False

    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=datetime(2027, 3, 28, 12, tzinfo=UTC),
        school_year_id=seed.year.id,
    )
    protected = bundle.snapshot.protected_dates
    assert date(2027, 3, 28) in protected
    assert date(2027, 3, 29) not in protected
    assert max(protected) == date(2027, 3, 28)

    # At 23:30 UTC on 2027-03-28, UTC is still 28 March while Europe/Lisbon is 29 March 00:30 WEST.
    after_midnight_lisbon = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=datetime(2027, 3, 28, 23, 30, tzinfo=UTC),
        school_year_id=seed.year.id,
    )
    assert after_midnight_lisbon.snapshot.protected_dates == frozenset()

    assert await publication.published_dates(
        db_session,
        seed.organization.id,
        year_dates=[date(2027, 3, 27), date(2027, 3, 28), date(2027, 3, 29)],
    ) == frozenset({date(2027, 3, 27), date(2027, 3, 28)})


async def test_f6_i09_fingerprint_unchanged_when_option_disabled_and_changes_when_published(
    db_session,
):
    organization = models.Organization(name="Publication Policy", plan_status="active")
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
    await db_session.flush()
    state = models.SchedulerSchoolYearState(
        organization_id=organization.id, school_year_id=school_year.id
    )
    db_session.add_all(
        [
            state,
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
    expected = {
        "editable_start_date": "2026-01-05",
        "grid_days": [0],
        "repair_stability_window_days": 0,
        "school_timezone": "Europe/Lisbon",
        "school_today": "2026-01-05",
    }

    disabled = await service.repair_policy_snapshot(organization.id, school_year.id, now=instant)
    assert disabled.snapshot == expected
    assert disabled.value == payload_digest(expected)

    settings.publish_by_periods_enabled = True
    await db_session.flush()
    enabled_without_date = await service.repair_policy_snapshot(
        organization.id, school_year.id, now=instant
    )
    assert enabled_without_date.snapshot == expected
    assert enabled_without_date.value == disabled.value

    state.published_until = date(2026, 2, 15)
    await db_session.flush()
    published = await service.repair_policy_snapshot(organization.id, school_year.id, now=instant)
    assert published.snapshot == {
        **expected,
        "editable_start_date": "2026-02-16",
        "published_until": "2026-02-15",
    }
    assert published.editable_start_date == date(2026, 2, 16)
    assert published.value != disabled.value
    assert published.value == payload_digest(published.snapshot)
