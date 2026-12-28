"""Phase 4 S2: school rules from the database into snapshot, fingerprint and substitutes.

F4-R24, F4-R26, F4-R29 and F4-R48 against the real schema and tenant keys.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app import models, schemas
from app.scheduler.domain.candidate import SchedulingStrategy
from app.scheduler.domain.capacity import eligible_periods
from app.scheduler.domain.class_day_shape import ShortDay
from app.scheduler.domain.demand import ExecutionEntry, ModuleCredit
from app.scheduler.domain.diagnostics import diagnose_protected_availability
from app.scheduler.domain.role_capacity import iso_week_of
from app.scheduler.domain.rule_primitives import ClassHourRules
from app.scheduler.domain.school_rules import TargetKind, rule_sentence
from app.scheduler.domain.serialization import snapshot_to_dict
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularRequirement,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
    SchedulerProposalV1,
)
from app.scheduler.infrastructure.occurrences import (
    get_substitute_diagnostics,
    update_occurrence,
)
from app.scheduler.infrastructure.operations import record_lesson_log
from app.scheduler.infrastructure.progress import record_execution
from app.scheduler.infrastructure.proposals import approve_proposal, reject_proposal
from app.scheduler.infrastructure.queries import current_proposal, proposal_diff
from app.scheduler.infrastructure.rule_translation import load_school_rules
from app.scheduler.infrastructure.snapshot import load_snapshot
from app.services.scheduler_fingerprint_service import SchedulerFingerprintService
from tests._support.db_fixtures import create_teacher_profile
from tests._support.scheduler_v1 import (
    MOMENT,
    add_lesson,
    add_version,
    seed_generatable_school,
    set_stability_window,
)
from tests.integration.committed.joint_lesson_support import add_joint_lesson, seed_joint_pair
from tests.integration.committed.test_partial_proposal_lifecycle import _enqueue, _run_worker
from tests.integration.committed.test_scheduler_buildings_snapshot import (
    _active_grid,
    _add_building,
    _first_building,
)
from tests.integration.committed.test_scheduler_roles_snapshot import (
    _candidate_diagnostics,
    _occurrence_school,
    _role_type,
)

pytestmark = pytest.mark.postgresql

NOW = datetime(2026, 9, 8, 12, 0, tzinfo=UTC)
PAST, FIRST, SECOND = date(2026, 9, 7), date(2026, 9, 14), date(2026, 9, 15)
HOLIDAYS = {"starts_on": FIRST, "ends_on": SECOND}
COMPLETE = SchedulingStrategy.COMPLETE_GENERATION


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


async def _publish(db_session, seed, version, lessons: dict[str, tuple], *, hour: int = 8):
    """Each stable key maps to its date, position in the module and optional UTC hour."""
    for stable_key, (school_date, position, *at) in lessons.items():
        start = datetime.combine(school_date, time(*at or [hour]), tzinfo=UTC)
        lesson = await add_lesson(
            db_session,
            seed,
            version,
            stable_key=stable_key,
            school_date=school_date,
            start=start,
            end=start + timedelta(minutes=50),
        )
        db_session.add(
            SchedulerLessonSliceV1(
                organization_id=seed.organization.id,
                school_year_id=seed.year.id,
                lesson_id=lesson.id,
                module_id=seed.module.id,
                offset_minutes=position * 50,
                minutes=50,
            )
        )


async def _published_school(db_session, suffix: str):
    """One lesson already given and two inside the stability window."""
    seed = await _school(db_session, suffix, module_minutes=300)
    version = await add_version(db_session, seed, approved_at=NOW)
    await _publish(
        db_session, seed, version, {"101": (PAST, 0), "102": (FIRST, 1), "103": (SECOND, 2)}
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
    eligible = eligible_periods(snapshot, assignment, bundle.periods)
    assert eligible
    assert not _period_dates(eligible) & {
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


@pytest.mark.parametrize("case", ["general", "limited_to_class", "no_lessons", "max_hours"])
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
        "max_hours": ([{"teacher_id": teacher.id}], "TEACHER_HOURS"),
    }[case]

    await _add_rule(
        db_session,
        seed.organization.id,
        targets,
        kind=kind,
        dates=[lesson.school_date],
        params={"max_minutes": 1} if case == "max_hours" else {},
    )
    _, candidate = await _candidate_diagnostics(db_session, seed)

    assert candidate["eligible"] is False
    assert {row["code"] for row in candidate["exclusions"]} == {"school_rule"}


async def _teacher_display_name(db_session, teacher_id: int) -> str:
    return await db_session.scalar(
        select(models.OrganizationMembership.organization_display_name)
        .join(
            models.Teacher,
            models.Teacher.organization_membership_id == models.OrganizationMembership.id,
        )
        .where(models.Teacher.id == teacher_id)
    )


@pytest.mark.parametrize("where", ["class", "building"])
async def test_an_unavailability_limited_to_a_class_or_building_names_its_rule(db_session, where):
    seed = await _school(db_session, f"unavailable_name_{where}")
    organization_id = seed.organization.id
    first = await _first_building(db_session, organization_id)
    if where == "building":
        second = await _add_building(db_session, organization_id, name="Sede", code="SD")
        await _active_grid(db_session, organization_id, first.id, [(0, time(9), time(10))])
        await _active_grid(db_session, organization_id, second.id, [(0, time(8, 30), time(9, 30))])
        seed.class_.building_id = first.id
    targets = [{"teacher_id": seed.assignment.teacher_id}]
    if where == "class":
        targets.append({"class_id": seed.class_.id})
    else:
        targets.append({"building_id": first.id})
    rule = await _add_rule(db_session, organization_id, targets, dates=[FIRST])
    await db_session.commit()

    snapshot = (
        await _load(
            db_session,
            seed,
            strategy=SchedulingStrategy.COMPLETE_GENERATION,
            now=datetime(2026, 9, 8, 12, tzinfo=UTC),
        )
    ).snapshot

    loaded = next(
        row for row in await load_school_rules(db_session, organization_id) if row.id == rule.id
    )
    names = {
        (TargetKind.TEACHER, seed.assignment.teacher_id): await _teacher_display_name(
            db_session, seed.assignment.teacher_id
        ),
        (TargetKind.CLASS, seed.class_.id): seed.class_.name,
        (TargetKind.BUILDING, first.id): first.name,
    }
    expected = rule_sentence(loaded, names)
    blocks = [row for row in snapshot.school_rules.assignment_blocks if row.rule_id == rule.id]
    assert expected
    assert blocks
    assert {row.sentence for row in blocks} == {expected}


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


async def test_f4_i07_a_rule_over_a_given_lesson_leaves_it_protected_and_unchanged(db_session):
    seed = await _published_school(db_session, "i07")

    async def published_rows():
        rows = await db_session.execute(
            select(SchedulerLessonV1.__table__)
            .where(SchedulerLessonV1.organization_id == seed.organization.id)
            .order_by(SchedulerLessonV1.id)
        )
        return [tuple(row) for row in rows]

    before = await published_rows()
    await _add_rule(
        db_session,
        seed.organization.id,
        [{"teacher_id": seed.assignment.teacher_id}],
        starts_on=PAST,
        ends_on=SECOND,
    )

    snapshot = (await _load(db_session, seed)).snapshot

    assert _dates(snapshot.protected_lessons) == {PAST}
    assert diagnose_protected_availability(snapshot) == ()
    assert await published_rows() == before


@pytest.mark.parametrize("case", ["rule", "swap"])
async def test_a_rule_that_shrinks_the_week_excludes_the_substitute_by_the_role_cap(
    db_session, case
):
    seed, _version, lesson, teacher, _assignment = await _occurrence_school(
        db_session, suffix=f"_week_{case}"
    )
    organization_id = seed.organization.id
    tuesday = date.fromordinal(lesson.school_date.toordinal() + 1)
    teacher.availability_submitted = True
    slots = await db_session.scalars(
        select(models.Timeslot.id).where(models.Timeslot.organization_id == organization_id)
    )
    db_session.add_all(
        models.Availability(
            organization_id=organization_id,
            teacher_id=teacher.id,
            timeslot_id=slot_id,
            score=2,
            week=1,
        )
        for slot_id in slots.all()
    )
    role_type = await _role_type(db_session, organization_id, name="Direção", code="DIR")
    # 5 reserved minutes: 100 in the week leave room for the lesson, 50 do not.
    db_session.add(
        models.TeacherRole(
            organization_id=organization_id,
            teacher_id=teacher.id,
            role_type_id=role_type.id,
            annual_minutes=400,
            protected=False,
        )
    )
    await db_session.commit()
    _, candidate = await _candidate_diagnostics(db_session, seed)
    assert candidate["eligible"] is True, candidate["exclusions"]

    if case == "rule":
        fields = {"dates": [tuesday]}
    else:
        # Tuesday reads the marks of a Wednesday, and there is no Wednesday grid.
        wednesday = date.fromordinal(tuesday.toordinal() + 1)
        fields = {
            "kind": "SWAP_DAY",
            "params": {"from_date": wednesday.isoformat(), "to_date": tuesday.isoformat()},
        }
    await _add_rule(db_session, organization_id, [{"teacher_id": teacher.id}], **fields)
    _, candidate = await _candidate_diagnostics(db_session, seed)

    assert {row["code"] for row in candidate["exclusions"]} == {"role"}


# ------------------------------------------------------------------ substitutes, buildings


MONDAY_14 = date(2026, 9, 14)
TUESDAY_15, MONDAY_21 = date(2026, 9, 15), date(2026, 9, 21)


async def _substitution_school(db_session, suffix: str, *, joint: bool = False):
    """Buildings with different hours and one candidate who teaches in both.

    Class A is in Polo (09:00) and class B in Sede (08:30); a joint school puts
    both in Polo and publishes one lesson for the two. The candidate marks Monday
    and Tuesday in Polo and only Monday in Sede.
    """
    seed = await _school(db_session, suffix, module_minutes=100)
    organization_id = seed.organization.id
    polo = await _first_building(db_session, organization_id)
    sede = await _add_building(db_session, organization_id, name="Sede", code="SD")
    polo_grid = await _active_grid(
        db_session, organization_id, polo.id, [(0, time(9), time(9, 50)), (1, time(9), time(9, 50))]
    )
    sede_grid = await _active_grid(
        db_session,
        organization_id,
        sede.id,
        [(0, time(8, 30), time(9, 20)), (1, time(8, 30), time(9, 20))],
    )
    home = polo if joint else sede
    seed.class_.building_id = polo.id
    seed.room.building_id = polo.id
    room_b = models.Room(
        organization_id=organization_id,
        name="Sala B",
        capacity=60,
        room_type_id=seed.room.room_type_id,
        building_id=home.id,
    )
    class_b = models.Class(
        organization_id=organization_id,
        name="B",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=seed.course.id,
        building_id=home.id,
    )
    subject = models.Subject(
        name="Substituta",
        organization_id=organization_id,
        room_type_id=seed.subject.room_type_id,
    )
    db_session.add_all((room_b, class_b, subject))
    await db_session.flush()
    module = models.Module(
        organization_id=organization_id,
        subject_id=subject.id,
        name="Módulo",
        required_minutes=100,
        order=1,
    )
    db_session.add(module)
    teacher = await create_teacher_profile(
        db_session, organization_id=organization_id, name="Candidato"
    )

    async def assign(class_, subject_id, teacher_id, module_id, sequence):
        assignment = CurricularAssignment(
            organization_id=organization_id,
            school_year_id=seed.year.id,
            class_id=class_.id,
            subject_id=subject_id,
            teacher_id=teacher_id,
        )
        db_session.add(assignment)
        await db_session.flush()
        db_session.add(
            CurricularRequirement(
                organization_id=organization_id,
                assignment_id=assignment.id,
                module_id=module_id,
                sequence=sequence,
                required_minutes=100,
            )
        )
        return assignment

    await assign(seed.class_, subject.id, teacher.id, module.id, 3)
    await assign(class_b, subject.id, teacher.id, module.id, 3)
    planned_b = await assign(
        class_b, seed.subject.id, seed.assignment.teacher_id, seed.module.id, 1
    )

    if joint:
        # A joint substitute needs its own subject grouped for the same classes.
        group = models.JointLessonGroup(organization_id=organization_id, subject_id=subject.id)
        db_session.add(group)
        links = [
            models.ClassSubjectLink(
                organization_id=organization_id,
                class_id=class_.id,
                subject_id=subject.id,
                grade_level=class_.grade_level,
                teacher_id=teacher.id,
            )
            for class_ in (seed.class_, class_b)
        ]
        db_session.add_all(links)
        await db_session.flush()
        for link in links:
            await db_session.execute(
                models.joint_lesson_group_member.insert().values(
                    organization_id=organization_id,
                    group_id=group.id,
                    class_subject_link_id=link.id,
                )
            )
            await db_session.execute(
                models.class_subject_module.insert().values(
                    organization_id=organization_id,
                    class_subject_link_id=link.id,
                    module_id=module.id,
                )
            )
        await db_session.execute(
            models.joint_lesson_group_module.insert().values(
                organization_id=organization_id, group_id=group.id, module_id=module.id
            )
        )

    teacher.availability_submitted = True
    marked = [(polo_grid.id, 0), (polo_grid.id, 1), (sede_grid.id, 0)]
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

    version = await add_version(db_session, seed, approved_at=MOMENT)
    # 09:00 and 08:30 local are 08:00 and 07:30 UTC in September.
    b_start = time(8) if joint else time(7, 30)
    planned = [
        (seed.assignment.id, seed.room.id, time(8), "joint" if joint else "101"),
        (
            planned_b.id,
            seed.room.id if joint else room_b.id,
            b_start,
            "joint" if joint else "102",
        ),
    ]
    lessons = []
    for assignment_id, room_id, start, key in planned:
        begin = datetime.combine(MONDAY_14, start, tzinfo=UTC)
        lessons.append(
            await add_lesson(
                db_session,
                seed,
                version,
                stable_key=key,
                school_date=MONDAY_14,
                start=begin,
                end=begin + timedelta(minutes=50),
                room_id=room_id,
                assignment_id=assignment_id,
            )
        )
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    await db_session.flush()
    for lesson in lessons[:1] if joint else lessons:
        await record_lesson_log(
            db_session,
            organization_id,
            membership_id=seed.membership.id,
            lesson_id=lesson.id,
            status="OCCURRENCE",
            summary="Falta registada.",
            notes=None,
            now_utc=MOMENT,
            planning_relevant=True,
        )
    await db_session.commit()
    return seed, teacher, subject, class_b, polo, sede, lessons


async def _exclusion_codes(db_session, seed, lessons) -> list[set[str]]:
    codes = []
    for lesson in lessons:
        _, candidate = await _candidate_diagnostics(db_session, seed, lesson_db_id=lesson.id)
        codes.append({row["code"] for row in candidate["exclusions"]})
    return codes


async def _codes_under(db_session, seed, lessons, targets, **fields) -> list[set[str]]:
    rule = await _add_rule(db_session, seed.organization.id, targets, **fields)
    codes = await _exclusion_codes(db_session, seed, lessons)
    rule.status = "OFF"
    await db_session.commit()
    return codes


def _swap(source: date, target: date) -> dict:
    return {
        "kind": "SWAP_DAY",
        "params": {"from_date": source.isoformat(), "to_date": target.isoformat()},
    }


async def test_substitutes_follow_rules_and_swaps_of_one_building(db_session):
    seed, teacher, _subject, _class_b, polo, sede, lessons = await _substitution_school(
        db_session, "sub_buildings"
    )
    who = {"teacher_id": teacher.id}

    async def under(*targets, **fields):
        return await _codes_under(db_session, seed, lessons, [who, *targets], **fields)

    assert await _exclusion_codes(db_session, seed, lessons) == [set(), set()]
    assert await under({"building_id": sede.id}, dates=[MONDAY_14]) == [set(), {"school_rule"}]
    # Tuesday is marked in Polo and blank in Sede.
    swap_in = _swap(TUESDAY_15, MONDAY_14)
    assert await under({"building_id": sede.id}, **swap_in) == [set(), {"unavailable"}]
    assert await under({"building_id": polo.id}, **swap_in) == [set(), set()]
    # The day the teacher leaves is closed in every building.
    swap_out = _swap(MONDAY_14, TUESDAY_15)
    assert await under({"building_id": sede.id}, **swap_out) == [
        {"school_rule"},
        {"school_rule"},
    ]


async def test_substitutes_read_the_alternation_week_of_the_swapped_date(db_session):
    seed, teacher, _subject, _class_b, _polo, sede, lessons = await _substitution_school(
        db_session, "sub_weeks"
    )
    # Week 1 starts on 7 September: the lesson falls in week 2, which has no marks.
    teacher.availability_alternation_start = date(2026, 9, 7)
    await db_session.commit()
    assert await _exclusion_codes(db_session, seed, lessons) == [{"unavailable"}] * 2

    codes = await _codes_under(
        db_session,
        seed,
        lessons,
        [{"teacher_id": teacher.id}, {"building_id": sede.id}],
        **_swap(MONDAY_21, MONDAY_14),
    )

    assert codes == [{"unavailable"}, set()]


async def test_a_rule_that_reaches_one_class_excludes_the_joint_substitute(db_session):
    seed, teacher, subject, class_b, _polo, _sede, lessons = await _substitution_school(
        db_session, "sub_joint", joint=True
    )
    joint = lessons[:1]
    assert await _exclusion_codes(db_session, seed, joint) == [set()]
    one_class = {"class_id": class_b.id}

    for targets, fields in (
        ([{"teacher_id": teacher.id}, one_class], {}),
        ([{"subject_id": subject.id}, one_class], {"kind": "NO_LESSONS"}),
    ):
        codes = await _codes_under(db_session, seed, joint, targets, dates=[MONDAY_14], **fields)
        assert codes == [{"school_rule"}]


# ------------------------------------------------------------------ day swap inside the window


async def test_a_day_swap_moves_the_published_lesson_through_update_and_approval(
    db_session, monkeypatch
):
    """W27: decision of 22 December 2026, with the window closed to everything else.

    The old date is outside the window and the new one inside it. The lesson of
    the old date with a registered absence stays.
    """
    seed = await _school(db_session, "swap_move", module_minutes=200)
    organization_id = seed.organization.id
    await set_stability_window(db_session, seed, 6)
    db_session.add_all(
        models.Timeslot(
            organization_id=organization_id,
            day_of_week=weekday,
            start_time=time(hour),
            end_time=time(hour, 50),
        )
        for weekday, hour in ((0, 10), (2, 9), (2, 10))
    )
    tuesday, wednesday = date(2026, 9, 8), date(2026, 9, 9)
    monday, later = date(2026, 9, 21), date(2026, 9, 28)
    version = await add_version(db_session, seed, approved_at=MOMENT)
    await _publish(
        db_session,
        seed,
        version,
        {"101": (monday, 0), "102": (monday, 1, 9), "103": (tuesday, 2), "104": (later, 3)},
    )
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    await db_session.flush()
    absent_id = await db_session.scalar(
        select(SchedulerLessonV1.id).where(
            SchedulerLessonV1.organization_id == organization_id,
            SchedulerLessonV1.stable_key == "101",
        )
    )
    await record_lesson_log(
        db_session,
        organization_id,
        membership_id=seed.membership.id,
        lesson_id=absent_id,
        status="OCCURRENCE",
        summary="Falta registada.",
        notes=None,
        now_utc=MOMENT,
        planning_relevant=True,
    )
    # An absence to review blocks generation: the direction closed this one as a gap.
    log = await db_session.scalar(
        select(SchedulerLessonLogV1).where(SchedulerLessonLogV1.lesson_id == absent_id)
    )
    log.decision, log.decided_at = "GAP", MOMENT
    log.decided_by_membership_id = seed.membership.id
    await db_session.commit()
    plain = await _load(db_session, seed, now=MOMENT)
    assert wednesday in plain.snapshot.protected_dates
    assert monday not in plain.snapshot.protected_dates
    rule = await _add_rule(
        db_session,
        organization_id,
        [{"teacher_id": seed.assignment.teacher_id}],
        status="OFF",
        **_swap(monday, wednesday),
    )
    off = await _load(db_session, seed, now=MOMENT)
    assert (off.digest, off.snapshot.relocated_from) == (plain.digest, {})
    rule.status = "ACTIVE"

    async def update(key: str):
        seed.state.input_revision += 1
        seed.state.planning_revision += 1
        await db_session.commit()
        await _enqueue(db_session, seed, key=key, now=MOMENT)
        await db_session.commit()
        worker = await _run_worker(monkeypatch, now=MOMENT)
        assert worker["processed"][0]["status"] == "SUCCEEDED", worker
        proposal = await current_proposal(db_session, organization_id)
        diff = await proposal_diff(db_session, organization_id, proposal["proposal_id"])
        return proposal["proposal_id"], diff

    def moves(diff):
        return [
            (row["before"]["date"], row["before"]["start"], row["after"]["date"])
            for row in diff["physical"]
            if row["change_type"] == "MOVED"
        ]

    expected = [(monday.isoformat(), "10:00", wednesday.isoformat())]
    rejected_id, diff = await update("w27-first")
    assert moves(diff) == expected
    assert diff["counts"]["moved"] == 1
    metrics = (await db_session.get(SchedulerProposalV1, rejected_id)).metrics_json
    # The move, and the hours of the absence placed again, after the window.
    (added,) = [row for row in diff["physical"] if row["change_type"] != "MOVED"]
    assert added["change_type"] == "ADDED"
    assert date.fromisoformat(added["after"]["date"]) not in plain.snapshot.protected_dates
    assert metrics["changed_lessons"] == 2
    await reject_proposal(
        db_session,
        organization_id=organization_id,
        proposal_id=rejected_id,
        decided_by_membership_id=seed.membership.id,
        reason="Rever.",
        now_utc=MOMENT,
    )

    proposal_id, diff = await update("w27-again")
    assert moves(diff) == expected
    await approve_proposal(
        db_session,
        organization_id=organization_id,
        proposal_id=proposal_id,
        decided_by_membership_id=seed.membership.id,
        now_utc=MOMENT,
    )

    after = (await _load(db_session, seed, now=MOMENT)).snapshot
    assert after.relocated_from == {}
    assert wednesday in _dates(after.protected_lessons)
    assert monday not in _dates(after.baseline_lessons)

    _, diff = await update("w27-second")
    assert diff["physical"] == []
    assert wednesday in _dates(
        (await _load(db_session, seed, now=MOMENT)).snapshot.baseline_lessons
    )


async def test_class_hour_rules_reach_the_snapshot_by_building(db_session):
    seed = await _school(db_session, "class_hours")
    organization_id = seed.organization.id
    polo = await _first_building(db_session, organization_id)
    sede = await _add_building(db_session, organization_id, name="Sede", code="SD")
    await _active_grid(db_session, organization_id, polo.id, [(0, time(9), time(10))])
    await _active_grid(db_session, organization_id, sede.id, [(0, time(8, 30), time(9, 30))])
    seed.class_.building_id = polo.id
    await db_session.commit()
    assert (await _load(db_session, seed, strategy=COMPLETE)).snapshot.school_rules is None

    settings = await db_session.scalar(
        select(models.OrganizationGridSettings).where(
            models.OrganizationGridSettings.organization_id == organization_id
        )
    )
    if settings is None:
        settings = models.OrganizationGridSettings(organization_id=organization_id)
        db_session.add(settings)
    settings.class_max_day_minutes = 420
    settings.class_max_week_minutes = 2100
    settings.short_day_enabled = True
    db_session.add(
        models.BuildingLunchTurn(
            organization_id=organization_id,
            building_id=sede.id,
            start_time=time(12, 30),
            end_time=time(13, 30),
        )
    )
    await db_session.commit()

    hours = (await _load(db_session, seed, strategy=COMPLETE)).snapshot.school_rules.class_hours

    assert hours == ClassHourRules(420, 2100, ShortDay(180, 120, 180), ((sede.id, ((750, 810),)),))


async def test_lunch_turns_of_a_single_building_apply_to_classes_without_a_building(db_session):
    seed = await _school(db_session, "class_hours_one")
    organization_id = seed.organization.id
    building = await _first_building(db_session, organization_id)
    db_session.add(
        models.BuildingLunchTurn(
            organization_id=organization_id,
            building_id=building.id,
            start_time=time(12, 30),
            end_time=time(13, 30),
        )
    )
    await db_session.commit()

    snapshot = (await _load(db_session, seed, strategy=COMPLETE)).snapshot

    class_building = snapshot.class_building_on(seed.class_.id, snapshot.origin)
    assert snapshot.school_rules.class_hours.turns_for(class_building) == ((750, 810),)


async def test_lessons_already_given_this_week_count_for_the_teacher_maxima(db_session):
    seed = await _published_school(db_session, "given_week")
    teacher = {"teacher_id": seed.assignment.teacher_id}
    for kind, params in (
        ("TEACHER_HOURS", {"max_minutes": 100}),
        ("TEACHER_DAYS", {"max_days": 2}),
    ):
        await _add_rule(db_session, seed.organization.id, [teacher], kind=kind, params=params)
    settings = await db_session.scalar(
        select(models.OrganizationGridSettings).where(
            models.OrganizationGridSettings.organization_id == seed.organization.id
        )
    )
    if settings is None:
        settings = models.OrganizationGridSettings(organization_id=seed.organization.id)
        db_session.add(settings)
    settings.class_max_week_minutes = 600
    lesson = await db_session.scalar(
        select(SchedulerLessonV1).where(
            SchedulerLessonV1.organization_id == seed.organization.id,
            SchedulerLessonV1.stable_key == "101",
        )
    )
    seed.state.active_schedule_version_id = str(lesson.version_id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status="COMPLETED",
        summary="Aula dada.",
        notes=None,
        now_utc=NOW,
        planning_relevant=True,
    )
    await db_session.commit()

    rules = (await _load(db_session, seed)).snapshot.school_rules

    week = [limit for limit in rules.teacher_limits if PAST + timedelta(days=1) in limit.days]
    assert {(limit.max_minutes, limit.max_days) for limit in week} == {(50, None), (None, 1)}
    assert all(PAST not in limit.days for limit in week if limit.max_days is not None)
    assert rules.class_hours.given == ((seed.class_.id, *iso_week_of(PAST), 50),)


@pytest.mark.parametrize("case", ["own_block", "joint_block", "max_days"])
async def test_substitution_blocks_and_the_teacher_week(db_session, case):
    seed, _version, lesson, teacher, assignment = await _occurrence_school(
        db_session, suffix=f"_blocks_{case}"
    )
    organization_id = seed.organization.id
    local = lesson.starts_at.astimezone(ZoneInfo(seed.year.timezone))
    own = case == "own_block"
    day = lesson.school_date if own else lesson.school_date + timedelta(days=1)
    slot = await db_session.scalar(
        select(models.Timeslot)
        .where(
            models.Timeslot.organization_id == organization_id,
            models.Timeslot.day_of_week == day.weekday(),
            models.Timeslot.start_time == local.time(),
        )
        .limit(1)
    )
    log_id = await db_session.scalar(
        select(SchedulerLessonLogV1.id).where(SchedulerLessonLogV1.lesson_id == lesson.id)
    )
    class_ids = [seed.class_.id]
    if case == "joint_block":
        second = models.Class(
            organization_id=organization_id,
            course_id=seed.class_.course_id,
            name="Turma B",
            size=20,
            start_year=seed.class_.start_year,
            end_year=seed.class_.end_year,
            grade_level=seed.class_.grade_level,
        )
        db_session.add(second)
        await db_session.flush()
        class_ids.append(second.id)
    # In production each class has its own log; here the revision keeps the rows apart.
    for revision, class_id in enumerate(class_ids, start=1):
        db_session.add(
            models.OperationalScheduleBlock(
                organization_id=organization_id,
                origin_kind=models.OperationalBlockOrigin.V1,
                source_occurrence_revision=revision,
                source_v1_lesson_log_id=log_id,
                substitute_curricular_assignment_id=assignment.id,
                date=day,
                timeslot_id=slot.id,
                room_id=None,
                class_id=class_id,
                teacher_id=teacher.id,
                subject_id=assignment.subject_id,
                status=models.OperationalBlockStatus.ACTIVE,
                execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
            )
        )
    lesson_minutes = int((lesson.ends_at - lesson.starts_at).total_seconds() // 60)
    kind, params = {
        "own_block": ("TEACHER_HOURS", {"max_minutes": lesson_minutes}),
        "joint_block": ("TEACHER_HOURS", {"max_minutes": 2 * lesson_minutes}),
        "max_days": ("TEACHER_DAYS", {"max_days": 1}),
    }[case]
    await _add_rule(
        db_session, organization_id, [{"teacher_id": teacher.id}], kind=kind, params=params
    )

    _, candidate = await _candidate_diagnostics(db_session, seed, lesson_db_id=lesson.id)

    refused = "school_rule" in {row["code"] for row in candidate["exclusions"]}
    assert refused is (case == "max_days")


async def test_substitution_respects_a_module_hold_and_a_simultaneous_limit(db_session):
    seed, version, lesson, teacher, assignment = await _occurrence_school(
        db_session, suffix="_subject_rules"
    )
    organization_id = seed.organization.id
    module = await db_session.scalar(
        select(models.Module)
        .where(
            models.Module.organization_id == organization_id,
            models.Module.subject_id == assignment.subject_id,
        )
        .order_by(models.Module.order)
        .limit(1)
    )

    async def candidate_after_change() -> dict:
        diagnostics, _first = await _candidate_diagnostics(db_session, seed, lesson_db_id=lesson.id)
        return next(row for row in diagnostics["candidates"] if row["teacher_id"] == teacher.id)

    assert (await candidate_after_change())["eligible"] is True

    hold = await _add_rule(
        db_session,
        organization_id,
        [{"subject_id": assignment.subject_id}, {"module_id": module.id}],
        kind="NO_LESSONS",
        dates=[lesson.school_date],
    )
    held = await candidate_after_change()
    assert held["eligible"] is False
    assert {row["code"] for row in held["exclusions"]} == {"school_rule"}
    hold.status = "OFF"
    await db_session.commit()

    other_teacher = await create_teacher_profile(
        db_session, organization_id=organization_id, name="Outro professor"
    )
    other = CurricularAssignment(
        organization_id=organization_id,
        school_year_id=seed.year.id,
        class_id=seed.class_.id,
        subject_id=assignment.subject_id,
        teacher_id=other_teacher.id,
    )
    db_session.add(other)
    await db_session.flush()
    db_session.add(
        CurricularRequirement(
            organization_id=organization_id,
            assignment_id=other.id,
            module_id=module.id,
            sequence=1,
            required_minutes=module.required_minutes,
        )
    )
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="limit-other",
        school_date=lesson.school_date,
        start=lesson.starts_at,
        end=lesson.ends_at,
        room_id=seed.room.id,
        assignment_id=other.id,
    )
    await db_session.commit()
    limit = await _add_rule(
        db_session,
        organization_id,
        [{"subject_id": assignment.subject_id}],
        kind="MAX_SIMULTANEOUS",
        params={"max_teachers": 1},
        dates=[lesson.school_date],
    )
    limited = await candidate_after_change()
    assert limited["eligible"] is False
    assert {row["code"] for row in limited["exclusions"]} == {"school_rule"}
    limit.status = "OFF"
    await db_session.commit()
    assert (await candidate_after_change())["eligible"] is True


async def _candidate_subject_with_two_modules(db_session, suffix: str):
    seed, version, lesson, teacher, assignment = await _occurrence_school(db_session, suffix=suffix)
    organization_id = seed.organization.id
    module1 = await db_session.scalar(
        select(models.Module)
        .where(
            models.Module.organization_id == organization_id,
            models.Module.subject_id == assignment.subject_id,
        )
        .order_by(models.Module.order, models.Module.id)
        .limit(1)
    )
    requirement1 = await db_session.scalar(
        select(CurricularRequirement).where(
            CurricularRequirement.organization_id == organization_id,
            CurricularRequirement.assignment_id == assignment.id,
            CurricularRequirement.module_id == module1.id,
        )
    )
    credit = lesson.credit_minutes
    requirement1.required_minutes = credit
    module1.required_minutes = credit
    module2 = models.Module(
        organization_id=organization_id,
        subject_id=assignment.subject_id,
        name="Módulo B",
        required_minutes=credit,
        order=(module1.order or 0) + 1,
    )
    db_session.add(module2)
    await db_session.flush()
    db_session.add(
        CurricularRequirement(
            organization_id=organization_id,
            assignment_id=assignment.id,
            module_id=module2.id,
            sequence=4,
            required_minutes=credit,
        )
    )
    await db_session.commit()
    return seed, version, lesson, teacher, assignment, module1, module2


async def _teacher_candidate(db_session, seed, lesson, teacher) -> dict:
    diagnostics = await get_substitute_diagnostics(
        db_session, seed.organization.id, await _occurrence_id(db_session, seed, lesson)
    )
    return next(row for row in diagnostics["candidates"] if row["teacher_id"] == teacher.id)


async def _occurrence_id(db_session, seed, lesson) -> int:
    log = await db_session.scalar(
        select(SchedulerLessonLogV1.id).where(
            SchedulerLessonLogV1.organization_id == seed.organization.id,
            SchedulerLessonLogV1.lesson_id == lesson.id,
        )
    )
    return log


async def test_substitute_module_credit_follows_executed_progress_and_earlier_lessons(
    db_session,
):
    (
        seed,
        _version,
        lesson,
        teacher,
        assignment,
        module1,
        module2,
    ) = await _candidate_subject_with_two_modules(db_session, "_module_credit")
    organization_id = seed.organization.id
    await record_execution(
        db_session,
        organization_id,
        seed.year.id,
        assignment.id,
        ExecutionEntry(
            origin="manual:module-credit",
            revision=1,
            author_id=seed.membership.id,
            reason="Executado",
            credits=(ModuleCredit(module1.id, lesson.credit_minutes),),
            recorded_at=MOMENT,
        ),
        planning_relevant=True,
    )
    await db_session.commit()

    hold2 = await _add_rule(
        db_session,
        organization_id,
        [{"subject_id": assignment.subject_id}, {"module_id": module2.id}],
        kind="NO_LESSONS",
        dates=[lesson.school_date],
    )
    excluded = await _teacher_candidate(db_session, seed, lesson, teacher)
    assert excluded["eligible"] is False
    assert {row["code"] for row in excluded["exclusions"]} == {"school_rule"}
    hold2.status = "OFF"
    await db_session.commit()

    hold1 = await _add_rule(
        db_session,
        organization_id,
        [{"subject_id": assignment.subject_id}, {"module_id": module1.id}],
        kind="NO_LESSONS",
        dates=[lesson.school_date],
    )
    offered = await _teacher_candidate(db_session, seed, lesson, teacher)
    assert offered["eligible"] is True
    log_id = await _occurrence_id(db_session, seed, lesson)
    log = await db_session.get(SchedulerLessonLogV1, log_id)
    await update_occurrence(
        db_session,
        organization_id,
        log_id,
        schemas.LessonOccurrenceUpdate(
            status=models.LessonOccurrenceStatus.SUBSTITUTED,
            version=log.revision,
            substitute_teacher_id=teacher.id,
            substitute_subject_id=assignment.subject_id,
        ),
        decided_by_membership_id=seed.membership.id,
        now_utc=lesson.ends_at,
    )
    block = await db_session.scalar(
        select(models.OperationalScheduleBlock).where(
            models.OperationalScheduleBlock.organization_id == organization_id,
            models.OperationalScheduleBlock.source_v1_lesson_log_id == log_id,
            models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
        )
    )
    assert block.module_id == module2.id
    hold1.status = "OFF"
    await db_session.commit()


async def test_earlier_published_lessons_move_a_substitute_into_a_held_module(db_session):
    (
        seed,
        version,
        lesson,
        teacher,
        assignment,
        _module1,
        module2,
    ) = await _candidate_subject_with_two_modules(db_session, "_earlier_credit")
    organization_id = seed.organization.id
    hold = await _add_rule(
        db_session,
        organization_id,
        [{"subject_id": assignment.subject_id}, {"module_id": module2.id}],
        kind="NO_LESSONS",
        dates=[lesson.school_date],
    )
    assert (await _teacher_candidate(db_session, seed, lesson, teacher))["eligible"] is True
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="candidate-earlier",
        school_date=lesson.school_date - timedelta(days=7),
        start=lesson.starts_at - timedelta(days=7),
        end=lesson.ends_at - timedelta(days=7),
        credit_minutes=lesson.credit_minutes,
        room_id=seed.room.id,
        assignment_id=assignment.id,
    )
    await db_session.commit()

    excluded = await _teacher_candidate(db_session, seed, lesson, teacher)
    assert excluded["eligible"] is False
    assert {row["code"] for row in excluded["exclusions"]} == {"school_rule"}
    hold.status = "OFF"
    await db_session.commit()


async def test_a_lesson_given_this_morning_counts_for_the_blocks_of_today(db_session):
    """Phase 4 S11: an update at midday must not give a whole day maximum again."""
    seed = await _published_school(db_session, "given_block")
    midday = datetime.combine(PAST, time(12), tzinfo=UTC)
    subject = await db_session.get(models.Subject, seed.assignment.subject_id)
    subject.block_day_max = 2
    lesson = await db_session.scalar(
        select(SchedulerLessonV1).where(
            SchedulerLessonV1.organization_id == seed.organization.id,
            SchedulerLessonV1.stable_key == "101",
        )
    )
    seed.state.active_schedule_version_id = str(lesson.version_id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status="COMPLETED",
        summary="Aula dada.",
        notes=None,
        now_utc=midday,
        planning_relevant=True,
    )
    await db_session.commit()

    snapshot = (await _load(db_session, seed, now=midday)).snapshot

    ((assignment_id, day, start, end),) = snapshot.school_rules.block_rules.given
    assert (assignment_id, day, end - start) == (
        snapshot.assignments[0].assignment_id,
        PAST,
        50,
    )


async def test_a_substitution_to_be_given_counts_for_the_blocks_of_its_day(db_session):
    """Phase 4 S11: the substitute's own subject is already taught that day."""
    seed, _version, lesson, teacher, assignment = await _occurrence_school(
        db_session, suffix="_given_substitution"
    )
    organization_id = seed.organization.id
    subject = await db_session.get(models.Subject, assignment.subject_id)
    subject.block_day_max = 2
    local = lesson.starts_at.astimezone(ZoneInfo(seed.year.timezone))
    day = lesson.school_date + timedelta(days=1)
    slot = await db_session.scalar(
        select(models.Timeslot)
        .where(
            models.Timeslot.organization_id == organization_id,
            models.Timeslot.day_of_week == day.weekday(),
            models.Timeslot.start_time == local.time(),
        )
        .limit(1)
    )
    db_session.add(
        models.OperationalScheduleBlock(
            organization_id=organization_id,
            origin_kind=models.OperationalBlockOrigin.V1,
            source_occurrence_revision=1,
            source_v1_lesson_log_id=await db_session.scalar(
                select(SchedulerLessonLogV1.id).where(SchedulerLessonLogV1.lesson_id == lesson.id)
            ),
            substitute_curricular_assignment_id=assignment.id,
            date=day,
            timeslot_id=slot.id,
            room_id=None,
            class_id=seed.class_.id,
            teacher_id=teacher.id,
            subject_id=assignment.subject_id,
            status=models.OperationalBlockStatus.ACTIVE,
            execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
        )
    )
    await db_session.commit()

    snapshot = (await _load(db_session, seed, now=lesson.starts_at)).snapshot

    (unit,) = [
        row.assignment_id
        for row in snapshot.assignments
        if row.subject_id == assignment.subject_id and row.teacher_id == teacher.id
    ]
    start = slot.start_time.hour * 60 + slot.start_time.minute
    end = slot.end_time.hour * 60 + slot.end_time.minute
    assert [row for row in snapshot.school_rules.block_rules.given if row[1] == day] == [
        (unit, day, start, end)
    ]


async def _log(db_session, seed, lesson, status: str, *, now_utc: datetime, **options):
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status=status,
        summary="Registo.",
        notes=None,
        now_utc=now_utc,
        planning_relevant=True,
        **options,
    )


async def test_the_week_already_had_skips_absences_and_counts_a_joint_substitution_once(
    db_session,
):
    seed, class_b, assignment_b, group = await seed_joint_pair(
        db_session, clerk_user_id="p4s2_given", clerk_org_id="p4s2_org_given", module_minutes=300
    )
    organization_id = seed.organization.id
    version = await add_version(db_session, seed, approved_at=MOMENT)
    monday, tuesday, wednesday = FIRST, SECOND, FIRST + timedelta(days=2)
    pairs = []
    for key, day in (("201", monday), ("202", tuesday)):
        pairs.append(
            await add_joint_lesson(
                db_session,
                seed,
                assignment_b,
                version,
                stable_key=key,
                school_date=day,
                start=datetime.combine(day, time(8), tzinfo=UTC),
            )
        )
    (_present, absent_b), absent_both = pairs
    for lesson in (*pairs[0], *pairs[1]):
        lesson.teaching_unit_key = f"J:{group.id}"
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    await db_session.commit()
    now = datetime.combine(wednesday + timedelta(days=1), time(12), tzinfo=UTC)
    # Class B misses the first lesson; the teacher misses the second one.
    await _log(db_session, seed, absent_b, "OCCURRENCE", now_utc=now, absent_class_ids=[class_b.id])
    await _log(db_session, seed, absent_both[0], "OCCURRENCE", now_utc=now)
    seed.year.preferred_end_date = date(2027, 6, 30)
    seed.room.capacity = 60
    slots = [
        models.Timeslot(
            organization_id=organization_id,
            day_of_week=day.weekday(),
            start_time=time(9),
            end_time=time(9, 50),
        )
        for day in (monday, tuesday, wednesday)
    ]
    db_session.add_all(slots)
    await db_session.flush()
    slot = slots[-1]
    log_id = await db_session.scalar(
        select(SchedulerLessonLogV1.id).where(SchedulerLessonLogV1.lesson_id == absent_both[0].id)
    )
    for revision, class_id in enumerate((seed.class_.id, class_b.id), start=1):
        db_session.add(
            models.OperationalScheduleBlock(
                organization_id=organization_id,
                origin_kind=models.OperationalBlockOrigin.V1,
                source_occurrence_revision=revision,
                source_v1_lesson_log_id=log_id,
                substitute_curricular_assignment_id=seed.assignment.id,
                date=wednesday,
                timeslot_id=slot.id,
                room_id=None,
                class_id=class_id,
                teacher_id=seed.assignment.teacher_id,
                subject_id=seed.assignment.subject_id,
                status=models.OperationalBlockStatus.ACTIVE,
                execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
            )
        )
    await _add_rule(
        db_session,
        organization_id,
        [{"teacher_id": seed.assignment.teacher_id}],
        kind="TEACHER_HOURS",
        params={"max_minutes": 600},
    )
    settings = await db_session.scalar(
        select(models.OrganizationGridSettings).where(
            models.OrganizationGridSettings.organization_id == organization_id
        )
    )
    if settings is None:
        settings = models.OrganizationGridSettings(organization_id=organization_id)
        db_session.add(settings)
    settings.class_max_week_minutes = 900
    await db_session.commit()
    block = 50

    rules = (await _load(db_session, seed, now=now)).snapshot.school_rules

    week = [limit for limit in rules.teacher_limits if wednesday in limit.days]
    assert [limit.max_minutes for limit in week] == [600 - 50 - block]
    assert rules.class_hours.given == (
        (seed.class_.id, *iso_week_of(monday), 50 + block),
        (class_b.id, *iso_week_of(monday), block),
    )


@pytest.mark.parametrize(("maximum", "moved"), [(100, 1), (50, 0)])
async def test_a_day_swap_counts_the_lessons_already_given_in_the_target_week(
    db_session, maximum, moved
):
    seed = await _school(db_session, f"swap_given_{maximum}", module_minutes=300)
    version = await add_version(db_session, seed, approved_at=NOW)
    given, later = FIRST, FIRST + timedelta(days=7)
    await _publish(db_session, seed, version, {"101": (given, 0), "102": (later, 1)})
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    await db_session.commit()
    now = datetime.combine(given, time(12), tzinfo=UTC)
    lesson = await db_session.scalar(
        select(SchedulerLessonV1).where(
            SchedulerLessonV1.organization_id == seed.organization.id,
            SchedulerLessonV1.stable_key == "101",
        )
    )
    await _log(db_session, seed, lesson, "COMPLETED", now_utc=now)
    await db_session.commit()
    teacher = [{"teacher_id": seed.assignment.teacher_id}]
    await _add_rule(
        db_session,
        seed.organization.id,
        teacher,
        kind="TEACHER_HOURS",
        params={"max_minutes": maximum},
    )
    await _add_rule(db_session, seed.organization.id, teacher, **_swap(later, SECOND))

    snapshot = (await _load(db_session, seed, now=now)).snapshot

    assert len(snapshot.relocated_from) == moved
    assert snapshot.swap_gaps == ()


async def test_computers_room_courses_and_their_exception_reach_the_snapshot(db_session):
    seed = await _school(db_session, "room_facts", module_minutes=120)
    seed.subject.requires_computers = True
    seed.subject.is_technological = True
    seed.room.computers = 0
    computer_room = models.Room(
        name="Sala Computadores",
        capacity=30,
        computers=12,
        organization_id=seed.organization.id,
        room_type_id=seed.room.room_type_id,
    )
    db_session.add(computer_room)
    await db_session.flush()
    db_session.add(
        models.RoomCourse(
            organization_id=seed.organization.id,
            room_id=computer_room.id,
            course_id=seed.course.id,
        )
    )
    await db_session.commit()
    waived_day, normal_day = date(2027, 1, 4), date(2027, 1, 5)
    await _add_rule(
        db_session,
        seed.organization.id,
        [{"teacher_id": seed.assignment.teacher_id}],
        kind="ROOM_EXCEPTION",
        params={"without_computers": True},
        dates=[waived_day],
    )

    snapshot = (
        await _load(
            db_session,
            seed,
            strategy=SchedulingStrategy.COMPLETE_GENERATION,
            now=datetime(2026, 9, 8, 12, tzinfo=UTC),
        )
    ).snapshot
    rules = snapshot.school_rules

    assert rules is not None
    assignment_id = seed.assignment.id
    normal = rules.rooms_on(assignment_id, normal_day)
    assert normal.allowed == frozenset({computer_room.id})
    assert normal.preferred == ()
    assert normal.course_rooms == (computer_room.id,)
    waived = rules.rooms_on(assignment_id, waived_day)
    assert waived.allowed is None
    assert waived.preferred == ()
    assert waived.course_rooms == (computer_room.id,)


@pytest.mark.parametrize("where", ["own", "source"])
async def test_an_absent_lesson_does_not_fill_the_substitute_week(db_session, where):
    seed, version, lesson, teacher, assignment = await _occurrence_school(
        db_session, suffix=f"_absent_{where}"
    )
    organization_id = seed.organization.id
    start = lesson.starts_at + timedelta(days=1)
    minutes = int((lesson.ends_at - lesson.starts_at).total_seconds() // 60)

    async def add(of_version):
        added = await add_lesson(
            db_session,
            seed,
            of_version,
            stable_key="ill",
            school_date=lesson.school_date + timedelta(days=1),
            start=start,
            end=start + timedelta(minutes=minutes),
            assignment_id=assignment.id,
        )
        db_session.add(
            SchedulerLessonSliceV1(
                organization_id=organization_id,
                school_year_id=seed.year.id,
                lesson_id=added.id,
                module_id=await db_session.scalar(
                    select(CurricularRequirement.module_id).where(
                        CurricularRequirement.assignment_id == assignment.id
                    )
                ),
                offset_minutes=0,
                minutes=minutes,
            )
        )
        return added

    ill = await add(version)
    await db_session.flush()
    await _log(db_session, seed, ill, "OCCURRENCE", now_utc=start + timedelta(days=1))
    if where == "source":
        # The absence stayed on the lesson of the version this one came from.
        old = await add_version(db_session, seed, status="SUPERSEDED", digest="b" * 64)
        source = await add(old)
        await db_session.flush()
        ill.source_lesson_id = source.id
        log = await db_session.scalar(
            select(SchedulerLessonLogV1).where(SchedulerLessonLogV1.lesson_id == ill.id)
        )
        log.lesson_id = source.id
    await _add_rule(
        db_session,
        organization_id,
        [{"teacher_id": teacher.id}],
        kind="TEACHER_HOURS",
        params={"max_minutes": minutes},
    )

    _, candidate = await _candidate_diagnostics(db_session, seed, lesson_db_id=lesson.id)

    assert "school_rule" not in {row["code"] for row in candidate["exclusions"]}


@pytest.mark.parametrize("seats", [40, 1], ids=["usual-room", "activity"])
async def test_a_venue_room_is_shared_only_for_an_activity(db_session, seats):
    """S20: a gym with ordinary lessons and no request keeps the digest it had."""
    seed = await _school(db_session, f"venue_{seats}", module_minutes=300)
    organization_id = seed.organization.id
    polo = await _first_building(db_session, organization_id)
    gym_building = await _add_building(
        db_session, organization_id, name="Ginasio", code="GIN", has_own_grid=False
    )
    seed.class_.building_id = polo.id
    seed.room.building_id = polo.id
    gym = models.Room(
        name="Pavilhao",
        # One seat cannot hold the class: whatever is published there is an activity.
        capacity=seats,
        organization_id=organization_id,
        room_type_id=seed.room.room_type_id,
        building_id=gym_building.id,
    )
    db_session.add(gym)
    version = await add_version(db_session, seed, approved_at=NOW)
    await _publish(db_session, seed, version, {"101": (FIRST, 0)})
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    await db_session.flush()
    lesson = await db_session.scalar(
        select(SchedulerLessonV1).where(SchedulerLessonV1.organization_id == organization_id)
    )
    lesson.room_id = gym.id
    await db_session.commit()

    snapshot = (await _load(db_session, seed)).snapshot

    (assignment,) = snapshot.assignments
    assert (gym.id in assignment.eligible_room_ids) is (seats == 40)
    expected = set() if seats == 40 else {gym.id}
    assert snapshot.shared_room_ids == expected
    assert ("shared_room_ids" in snapshot_to_dict(snapshot)) is bool(expected)


@pytest.mark.parametrize("record", ["taught", "absence", "substituted"])
async def test_a_day_swap_counts_a_recorded_lesson_only_when_the_class_has_it(db_session, record):
    """Tuesday 9:00 has a record; the swap can only bring the other lesson to 11:00."""
    seed = await _school(db_session, f"swap_gap_{record}", module_minutes=300)
    organization_id, teacher_id = seed.organization.id, seed.assignment.teacher_id
    version = await add_version(db_session, seed, approved_at=NOW)
    source = FIRST + timedelta(days=7)
    await _publish(db_session, seed, version, {"101": (SECOND, 0), "102": (source, 1)})
    seed.state.active_schedule_version_id = str(version.id)
    seed.state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED
    db_session.add_all(
        models.Timeslot(
            organization_id=organization_id,
            day_of_week=SECOND.weekday(),
            start_time=time(hour),
            end_time=time(hour, 50),
        )
        for hour in (10, 11)
    )
    await db_session.commit()
    now = datetime.combine(SECOND, time(8, 55), tzinfo=UTC)
    lesson = await db_session.scalar(
        select(SchedulerLessonV1).where(
            SchedulerLessonV1.organization_id == organization_id,
            SchedulerLessonV1.stable_key == "101",
        )
    )
    await _log(
        db_session, seed, lesson, "COMPLETED" if record == "taught" else "OCCURRENCE", now_utc=now
    )
    if record == "substituted":
        db_session.add(
            models.OperationalScheduleBlock(
                organization_id=organization_id,
                origin_kind=models.OperationalBlockOrigin.V1,
                source_occurrence_revision=1,
                source_v1_lesson_log_id=await db_session.scalar(
                    select(SchedulerLessonLogV1.id).where(
                        SchedulerLessonLogV1.lesson_id == lesson.id
                    )
                ),
                substitute_curricular_assignment_id=seed.assignment.id,
                date=SECOND,
                timeslot_id=await db_session.scalar(
                    select(models.Timeslot.id).where(
                        models.Timeslot.organization_id == organization_id,
                        models.Timeslot.day_of_week == SECOND.weekday(),
                        models.Timeslot.start_time == time(9),
                    )
                ),
                class_id=seed.class_.id,
                teacher_id=teacher_id,
                subject_id=seed.assignment.subject_id,
                status=models.OperationalBlockStatus.ACTIVE,
                execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
            )
        )
    await db_session.commit()
    teacher = [{"teacher_id": teacher_id}]
    await _add_rule(
        db_session,
        organization_id,
        teacher,
        starts_on=SECOND,
        ends_on=SECOND,
        start_time=time(10),
        end_time=time(10, 50),
    )
    await _add_rule(db_session, organization_id, teacher, **_swap(source, SECOND))

    snapshot = (await _load(db_session, seed, now=now)).snapshot

    [moved] = snapshot.baseline_lessons
    assert (moved.period.school_date, moved.period.start_local) == (SECOND, time(11))
    found = [(row.class_id, row.day, row.before, row.opened) for row in snapshot.swap_gaps]
    assert found == ([] if record == "absence" else [(seed.class_.id, SECOND, 0, 50)])


async def test_a_gap_left_by_a_lesson_that_the_old_weekday_forbids_is_of_the_swap(db_session):
    """The teacher never teaches Monday at 10:00: a Tuesday read as a Monday loses that hour."""
    seed = await _school(db_session, "swap_evicts", module_minutes=300)
    organization_id = seed.organization.id
    version = await add_version(db_session, seed, approved_at=NOW)
    source = FIRST + timedelta(days=7)
    lessons = {"101": (SECOND, 0, 8), "102": (SECOND, 1, 9), "103": (SECOND, 2, 10)}
    await _publish(db_session, seed, version, {**lessons, "104": (source, 3)})
    db_session.add_all(
        models.Timeslot(
            organization_id=organization_id,
            day_of_week=weekday,
            start_time=time(hour),
            end_time=time(hour, 50),
        )
        for weekday in (source.weekday(), SECOND.weekday())
        for hour in (10, 11)
    )
    teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    teacher.availability_submitted = True
    await db_session.flush()
    slots = await db_session.execute(
        select(models.Timeslot.id, models.Timeslot.day_of_week, models.Timeslot.start_time).where(
            models.Timeslot.organization_id == organization_id
        )
    )
    db_session.add_all(
        models.Availability(
            organization_id=organization_id,
            teacher_id=teacher.id,
            timeslot_id=slot_id,
            score=2,
            week=1,
        )
        for slot_id, weekday, start in slots
        if (weekday, start) != (source.weekday(), time(10))
    )
    await db_session.commit()
    before = (await _load(db_session, seed)).snapshot
    assert len(before.baseline_lessons) == 4
    await _add_rule(
        db_session,
        organization_id,
        [{"teacher_id": seed.assignment.teacher_id}],
        **_swap(source, SECOND),
    )

    snapshot = (await _load(db_session, seed)).snapshot

    kept = [row.period.start_local for row in snapshot.baseline_lessons]
    assert kept == [time(9), time(11)]
    found = [(row.class_id, row.day, row.before, row.opened) for row in snapshot.swap_gaps]
    assert found == [(seed.class_.id, SECOND, 0, 50)]
