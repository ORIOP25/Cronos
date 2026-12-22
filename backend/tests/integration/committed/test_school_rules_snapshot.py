"""Phase 4 S2: school rules from the database into snapshot, fingerprint and substitutes.

F4-R24, F4-R26, F4-R29 and F4-R48 against the real schema and tenant keys.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time

import pytest
from sqlalchemy import select

from app import models
from app.scheduler.domain.candidate import SchedulingStrategy
from app.scheduler.domain.capacity import eligible_periods
from app.scheduler.domain.diagnostics import diagnose_protected_availability
from app.scheduler.infrastructure.models import SchedulerLessonSliceV1
from app.scheduler.infrastructure.rule_translation import load_school_rules
from app.scheduler.infrastructure.snapshot import load_snapshot
from app.services.scheduler_fingerprint_service import SchedulerFingerprintService
from tests._support.scheduler_v1 import (
    add_lesson,
    add_version,
    seed_generatable_school,
)
from tests.integration.committed.test_scheduler_buildings_snapshot import (
    _active_grid,
    _add_building,
    _first_building,
)
from tests.integration.committed.test_scheduler_roles_snapshot import (
    _candidate_diagnostics,
    _occurrence_school,
)

pytestmark = pytest.mark.postgresql

NOW = datetime(2026, 9, 8, 12, 0, tzinfo=UTC)
PAST, FIRST, SECOND = date(2026, 9, 7), date(2026, 9, 14), date(2026, 9, 15)
HOLIDAYS = {"starts_on": FIRST, "ends_on": SECOND}


async def _add_rule(db_session, organization_id, targets, *, kind="UNAVAILABLE", **fields):
    rule = models.SchoolRule(
        organization_id=organization_id,
        kind=kind,
        strength="HARD",
        target_count=len(targets),
        targets=[
            models.SchoolRuleTarget(organization_id=organization_id, **target) for target in targets
        ],
        **fields,
    )
    db_session.add(rule)
    await db_session.commit()
    return rule


async def _school(db_session, suffix: str, **kwargs):
    return await seed_generatable_school(
        db_session,
        clerk_user_id=f"p4s2_{suffix}",
        clerk_org_id=f"p4s2_org_{suffix}",
        **kwargs,
    )


async def _load(db_session, seed, *, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY, now=NOW):
    return await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=strategy,
        now_utc=now,
        school_year_id=seed.year.id,
    )


async def _published_school(db_session, suffix: str):
    """One lesson already given and two inside the stability window."""
    seed = await _school(db_session, suffix, module_minutes=300)
    version = await add_version(db_session, seed, approved_at=NOW)
    for key, school_date in enumerate((PAST, FIRST, SECOND), start=101):
        lesson = await add_lesson(
            db_session,
            seed,
            version,
            stable_key=str(key),
            school_date=school_date,
            start=datetime.combine(school_date, time(8), tzinfo=UTC),
            end=datetime.combine(school_date, time(8, 50), tzinfo=UTC),
        )
        db_session.add(
            SchedulerLessonSliceV1(
                organization_id=seed.organization.id,
                school_year_id=seed.year.id,
                lesson_id=lesson.id,
                module_id=seed.module.id,
                offset_minutes=(key - 101) * 50,
                minutes=50,
            )
        )
    await db_session.commit()
    return seed


def _dates(lessons) -> set[date]:
    return {row.period.school_date for row in lessons}


def _period_dates(periods) -> set[date]:
    return {row.school_date for row in periods}


@pytest.mark.parametrize("case", ["general", "limited_to_class", "no_lessons"])
async def test_f4_r48_holidays_inside_the_window_release_the_future_lessons(db_session, case):
    seed = await _published_school(db_session, f"r48_{case}")
    before = (await _load(db_session, seed)).snapshot
    assert _dates(before.protected_lessons) == {PAST, FIRST, SECOND}
    teacher = {"teacher_id": seed.assignment.teacher_id}
    targets, kind = {
        "general": ([teacher], "UNAVAILABLE"),
        "limited_to_class": ([teacher, {"class_id": seed.class_.id}], "UNAVAILABLE"),
        "no_lessons": ([{"subject_id": seed.subject.id}], "NO_LESSONS"),
    }[case]

    await _add_rule(db_session, seed.organization.id, targets, kind=kind, **HOLIDAYS)
    bundle = await _load(db_session, seed)
    snapshot = bundle.snapshot

    (assignment,) = snapshot.assignments
    # F4-R24: the future lessons are released and the given one stays.
    assert _dates(snapshot.protected_lessons) == {PAST}
    assert not _period_dates(eligible_periods(snapshot, assignment, bundle.periods)) & {
        FIRST,
        SECOND,
    }
    assert diagnose_protected_availability(snapshot) == ()
    # F4-R24: the past lesson stays, and loading changes no published row.


async def test_f4_r26_a_rule_created_and_turned_off_gives_back_digest_and_fingerprint(db_session):
    seed = await _school(db_session, "r26")
    await db_session.commit()
    service = SchedulerFingerprintService(db_session)

    async def state():
        bundle = await _load(
            db_session,
            seed,
            strategy=SchedulingStrategy.COMPLETE_GENERATION,
            now=datetime(2026, 9, 1, 8, 0, tzinfo=UTC),
        )
        fingerprint = await service.generation_input_fingerprint(
            seed.organization.id,
            seed.year.id,
            models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
        )
        return bundle.digest, fingerprint

    digest, fingerprint = await state()
    assert "school_rules" not in fingerprint.snapshot

    rule = await _add_rule(
        db_session,
        seed.organization.id,
        [{"teacher_id": seed.assignment.teacher_id}],
        **HOLIDAYS,
    )
    with_rule_digest, with_rule = await state()
    assert with_rule_digest != digest
    assert with_rule.value != fingerprint.value
    assert [row["kind"] for row in with_rule.snapshot["school_rules"]] == ["UNAVAILABLE"]

    rule.status = "OFF"
    await db_session.commit()

    off_digest, off = await state()
    assert (off_digest, off.value) == (digest, fingerprint.value)


async def test_rules_of_another_school_never_reach_the_snapshot(db_session):
    seed = await _school(db_session, "iso_a")
    other = await _school(db_session, "iso_b")
    await db_session.commit()
    now = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)
    complete = SchedulingStrategy.COMPLETE_GENERATION
    before = await _load(db_session, seed, strategy=complete, now=now)

    await _add_rule(
        db_session, other.organization.id, [{"teacher_id": other.assignment.teacher_id}]
    )
    after = await _load(db_session, seed, strategy=complete, now=now)

    assert after.digest == before.digest
    assert await load_school_rules(db_session, seed.organization.id) == ()
    assert len(await load_school_rules(db_session, other.organization.id)) == 1


async def test_f4_r29_a_building_rule_follows_the_building_of_the_class_that_day(db_session):
    seed = await _school(db_session, "r29", module_minutes=120)
    organization_id = seed.organization.id
    polo = await _first_building(db_session, organization_id)
    sede = await _add_building(db_session, organization_id, name="Sede", code="SD")
    polo_grid = await _active_grid(
        db_session, organization_id, polo.id, [(2, time(9), time(10)), (3, time(9), time(10))]
    )
    sede_grid = await _active_grid(
        db_session,
        organization_id,
        sede.id,
        [(2, time(8, 30), time(9, 30)), (3, time(8, 30), time(9, 30))],
    )
    seed.class_.building_id = polo.id
    db_session.add(
        models.ClassBuildingDay(
            organization_id=organization_id, class_id=seed.class_.id, building_id=sede.id, weekday=3
        )
    )
    db_session.add(
        models.Room(
            organization_id=organization_id,
            name="Sala Sede",
            capacity=25,
            room_type_id=seed.room.room_type_id,
            building_id=sede.id,
        )
    )
    # The teacher teaches in both buildings and marks Wednesday only in one.
    teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    teacher.availability_submitted = True
    await db_session.flush()
    marked = [(polo_grid.id, 2), (polo_grid.id, 3), (sede_grid.id, 3)]
    for grid_id, weekday in marked:
        slot_id = await db_session.scalar(
            select(models.Timeslot.id).where(
                models.Timeslot.grid_version_id == grid_id,
                models.Timeslot.day_of_week == weekday,
            )
        )
        db_session.add(
            models.Availability(
                organization_id=organization_id,
                teacher_id=teacher.id,
                timeslot_id=slot_id,
                score=2,
                week=1,
            )
        )
    await db_session.commit()

    async def hours(*targets, **fields):
        rule = await _add_rule(
            db_session, organization_id, [{"teacher_id": teacher.id}, *targets], **fields
        )
        bundle = await _load(
            db_session,
            seed,
            strategy=SchedulingStrategy.COMPLETE_GENERATION,
            now=datetime(2026, 9, 1, 8, 0, tzinfo=UTC),
        )
        (assignment,) = bundle.snapshot.assignments
        eligible = eligible_periods(bundle.snapshot, assignment, bundle.periods)
        rule.status = "OFF"
        await db_session.commit()
        return {row.start_local for row in eligible}

    assert await hours(status="OFF") == {time(9), time(8, 30)}
    assert await hours({"building_id": sede.id}) == {time(9)}
    assert await hours(start_time=time(9), end_time=time(10)) == set()
    assert await hours({"building_id": polo.id}, start_time=time(9), end_time=time(10)) == {
        time(8, 30)
    }


@pytest.mark.parametrize("case", ["general", "limited_to_class", "no_lessons"])
async def test_a_rule_excludes_the_substitute(db_session, case):
    seed, _version, lesson, teacher, assignment = await _occurrence_school(
        db_session, suffix=f"_rule_{case}"
    )
    _, candidate = await _candidate_diagnostics(db_session, seed)
    assert candidate["eligible"] is True
    targets, kind = {
        "general": ([{"teacher_id": teacher.id}], "UNAVAILABLE"),
        "limited_to_class": (
            [{"teacher_id": teacher.id}, {"class_id": seed.class_.id}],
            "UNAVAILABLE",
        ),
        "no_lessons": ([{"subject_id": assignment.subject_id}], "NO_LESSONS"),
    }[case]

    await _add_rule(
        db_session, seed.organization.id, targets, kind=kind, dates=[lesson.school_date]
    )
    _, candidate = await _candidate_diagnostics(db_session, seed)

    assert candidate["eligible"] is False
    assert {row["code"] for row in candidate["exclusions"]} == {"school_rule"}


async def test_a_teacher_who_swapped_into_the_day_is_offered_by_the_swapped_marks(db_session):
    seed, _version, lesson, teacher, _assignment = await _occurrence_school(
        db_session, suffix="_swap"
    )
    lesson_day = lesson.school_date
    other_day = date.fromordinal(lesson_day.toordinal() + 1)
    teacher.availability_submitted = True
    other_slot = await db_session.scalar(
        select(models.Timeslot.id).where(
            models.Timeslot.organization_id == seed.organization.id,
            models.Timeslot.day_of_week == other_day.weekday(),
        )
    )
    db_session.add(
        models.Availability(
            organization_id=seed.organization.id,
            teacher_id=teacher.id,
            timeslot_id=other_slot,
            score=2,
            week=1,
        )
    )
    await db_session.commit()
    _, candidate = await _candidate_diagnostics(db_session, seed)
    assert {row["code"] for row in candidate["exclusions"]} == {"unavailable"}

    await _add_rule(
        db_session,
        seed.organization.id,
        [{"teacher_id": teacher.id}],
        kind="SWAP_DAY",
        params={"from_date": other_day.isoformat(), "to_date": lesson_day.isoformat()},
    )
    _, candidate = await _candidate_diagnostics(db_session, seed)

    assert candidate["eligible"] is True, candidate["exclusions"]
