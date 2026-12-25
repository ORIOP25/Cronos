"""S22: the lessons of student groups are stored, shown, and keep their teacher busy."""

from __future__ import annotations

from datetime import UTC, date, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event, select

from app import models
from app.config import settings
from app.scheduler.domain.candidate import SchedulingStrategy
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure import operations, proposals
from app.scheduler.infrastructure.group_lessons import load_group_lessons
from app.scheduler.infrastructure.models import (
    SchedulerGroupLessonV1,
    SchedulerLessonLogV1,
    SchedulerLessonV1,
    SchedulerVersionV1,
)
from app.scheduler.infrastructure.queries import current_proposal
from app.scheduler.infrastructure.snapshot import load_snapshot
from tests._support.db_fixtures import create_teacher_profile, test_engine
from tests._support.scheduler_v1 import (
    MOMENT,
    add_lesson,
    add_version,
    lesson_interval,
    run_job,
    seed_generatable_school,
    set_stability_window,
)
from tests.integration.committed.test_school_rules_snapshot import _add_rule, _publish, _swap

pytestmark = pytest.mark.postgresql

MONDAY = date(2026, 9, 7)
TOKEN = "s22-public-token-0123456789"


async def _school(db_session, suffix: str) -> SimpleNamespace:
    """Class A with one lesson a week slot, and a group of 5 with its own teacher and room."""
    seed = await seed_generatable_school(
        db_session, clerk_user_id=f"s22_{suffix}", clerk_org_id=f"s22_org_{suffix}"
    )
    teacher = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name=f"Grupo {suffix}"
    )
    room = models.Room(
        name="Sala Grupo",
        capacity=25,
        organization_id=seed.organization.id,
        room_type_id=seed.room.room_type_id,
    )
    db_session.add(room)
    await db_session.flush()
    group = models.StudentGroup(
        organization_id=seed.organization.id,
        name="Nível secreto",
        teacher_id=teacher.id,
        room_id=room.id,
        weekly_minutes=50,
        lessons_per_day=1,
        # One lesson, in the week that the tests look at.
        starts_on=MONDAY,
        ends_on=date(2026, 9, 13),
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
    await db_session.commit()
    return SimpleNamespace(
        seed=seed,
        org_id=seed.organization.id,
        teacher_id=teacher.id,
        room_id=room.id,
        group_id=group.id,
    )


async def _week(db_session, school, **filters) -> list[dict]:
    filters.setdefault("class_id", None)
    filters.setdefault("teacher_id", None)
    return await operations.week_schedule(db_session, school.org_id, week_start=MONDAY, **filters)


def _group_slots(slots: list[dict]) -> list[dict]:
    return [slot for slot in slots if slot["block_source"] == "group"]


async def _rows(db_session, school) -> list[SchedulerGroupLessonV1]:
    return list(
        await db_session.scalars(
            select(SchedulerGroupLessonV1)
            .where(SchedulerGroupLessonV1.organization_id == school.org_id)
            .order_by(SchedulerGroupLessonV1.starts_at)
        )
    )


async def _approve(db_session, school, proposal_id: int) -> None:
    await proposals.approve_proposal(
        db_session,
        organization_id=school.org_id,
        proposal_id=proposal_id,
        decided_by_membership_id=school.seed.membership.id,
        now_utc=MOMENT,
    )


async def test_group_lessons_are_saved_previewed_and_shown(db_session, monkeypatch):
    school = await _school(db_session, "saved")

    await run_job(db_session, monkeypatch, school.seed, key="s22:saved")
    proposal = await current_proposal(db_session, school.org_id)
    [stored] = await _rows(db_session, school)
    starts_at = stored.starts_at.astimezone(UTC)
    assert stored.stable_key == f"g{school.group_id}-{starts_at:%Y%m%d-%H%M}"
    local_start = f"{stored.starts_at.astimezone(ZoneInfo('Europe/Lisbon')):%H:%M}"
    preview = _group_slots(
        await _week(
            db_session,
            school,
            class_id=school.seed.class_.id,
            proposal_id=proposal["proposal_id"],
        )
    )
    assert [slot["student_group"]["id"] for slot in preview] == [school.group_id]

    await _approve(db_session, school, proposal["proposal_id"])

    [class_slot] = _group_slots(await _week(db_session, school, class_id=school.seed.class_.id))
    assert class_slot["timeslot"]["start_time"] == local_start
    assert class_slot["subject"] is None
    assert class_slot["teacher"]["id"] == school.teacher_id
    assert class_slot["room"] == {"id": school.room_id, "name": "Sala Grupo"}
    assert class_slot["class_info"] == {"id": school.seed.class_.id, "name": "A"}
    assert [row["id"] for row in class_slot["class_infos"]] == [school.seed.class_.id]
    assert class_slot["can_complete"] is False
    assert class_slot["can_create_occurrence"] is False
    [teacher_slot] = await _week(db_session, school, teacher_id=school.teacher_id)
    assert teacher_slot["class_info"] is None
    assert teacher_slot["student_group"]["name"] == "Nível secreto"
    lesson_teachers = set(
        await db_session.scalars(
            select(SchedulerLessonV1.teacher_id).where(
                SchedulerLessonV1.organization_id == school.org_id
            )
        )
    )
    assert school.teacher_id not in lesson_teachers
    assert not list(
        await db_session.scalars(
            select(SchedulerLessonLogV1.id).where(
                SchedulerLessonLogV1.organization_id == school.org_id
            )
        )
    )
    version_id = await db_session.scalar(
        select(SchedulerVersionV1.id).where(
            SchedulerVersionV1.organization_id == school.org_id,
            SchedulerVersionV1.status == "ACTIVE",
        )
    )
    loaded = await load_group_lessons(
        db_session, school.org_id, school.seed.year.id, version_id, "Europe/Lisbon"
    )
    [lesson] = loaded
    assert (lesson.group_id, lesson.teacher_id, lesson.room_id, lesson.class_ids) == (
        school.group_id,
        school.teacher_id,
        school.room_id,
        (school.seed.class_.id,),
    )
    assert lesson.period.start_utc == stored.starts_at


async def test_the_api_returns_the_group_slot(async_client, db_session, monkeypatch):
    school = await _school(db_session, "api")
    await run_job(db_session, monkeypatch, school.seed, key="s22:api")
    proposal = await current_proposal(db_session, school.org_id)
    await _approve(db_session, school, proposal["proposal_id"])

    response = await async_client.get(
        f"{settings.API_V1_STR}/schedule/week",
        params={"week_start": str(MONDAY), "class_id": school.seed.class_.id},
        headers={"Authorization": "Bearer test_s22_api"},
    )

    assert response.status_code == 200, response.text
    [slot] = [row for row in response.json() if row["block_source"] == "group"]
    assert slot["student_group"] == {"id": school.group_id, "name": "Nível secreto"}
    assert slot["subject"] is None


def _group_row(school, version, start, end) -> SchedulerGroupLessonV1:
    return SchedulerGroupLessonV1(
        organization_id=school.org_id,
        school_year_id=school.seed.year.id,
        version_id=version.id,
        group_id=school.group_id,
        stable_key="g-shown",
        teacher_id=school.teacher_id,
        room_id=school.room_id,
        starts_at=start,
        ends_at=end,
    )


async def _published(db_session, school) -> SchedulerVersionV1:
    """A published Monday 09:00 lesson of class A and a group lesson at the same hour."""
    version = await add_version(db_session, school.seed)
    start, end = lesson_interval(MONDAY, 8, 50)  # 09:00 in Lisbon
    await add_lesson(
        db_session,
        school.seed,
        version,
        stable_key="1",
        school_date=MONDAY,
        start=start,
        end=end,
    )
    db_session.add(_group_row(school, version, start, end))
    school.seed.state.active_schedule_version_id = str(version.id)
    await db_session.commit()
    return version


async def test_the_public_timetable_names_no_group_and_no_teacher(async_client, db_session):
    school = await _school(db_session, "public")
    await _published(db_session, school)
    db_session.add(
        models.OrganizationSettings(
            organization_id=school.org_id,
            public_timetable_enabled=True,
            public_timetable_token=TOKEN,
        )
    )
    await db_session.commit()

    response = await async_client.get(
        f"{settings.API_V1_STR}/public/timetables/{TOKEN}/week",
        params={"class_id": school.seed.class_.id, "week_start": str(MONDAY)},
    )

    assert response.status_code == 200, response.text
    subject_slot, group_slot = sorted(response.json(), key=lambda row: row["subject_name"])[::-1]
    assert subject_slot["subject_name"] == "Subject"
    assert group_slot["subject_name"] == "Aula de grupo"
    assert group_slot["subject_id"] is None
    assert group_slot["group_lesson"] is True
    assert "group_lesson" not in subject_slot
    assert group_slot["room_name"] == "Sala Grupo"
    assert group_slot["start_time"] == subject_slot["start_time"] == "09:00"
    assert "Nível secreto" not in response.text
    assert "Grupo public" not in response.text


async def test_a_group_without_classes_keeps_its_stored_lessons(db_session):
    school = await _school(db_session, "empty")
    version = await _published(db_session, school)
    group = await db_session.get(models.StudentGroup, school.group_id)
    await db_session.refresh(group, ["classes"])
    group.classes.clear()
    await db_session.commit()

    [lesson] = await load_group_lessons(
        db_session, school.org_id, school.seed.year.id, version.id, "Europe/Lisbon"
    )

    assert lesson.class_ids == ()
    assert not _group_slots(await _week(db_session, school, class_id=school.seed.class_.id))


async def test_another_school_sees_no_group_lesson(db_session):
    school = await _school(db_session, "own")
    version = await _published(db_session, school)
    other = await _school(db_session, "other")

    assert (
        await load_group_lessons(
            db_session, other.org_id, school.seed.year.id, version.id, "Europe/Lisbon"
        )
        == ()
    )
    assert not _group_slots(await _week(db_session, other, class_id=school.seed.class_.id) or [])


async def test_a_school_without_group_lessons_pays_one_query(db_session):
    school = await _school(db_session, "none")
    version = await add_version(db_session, school.seed)
    start, end = lesson_interval(MONDAY, 8, 50)
    await add_lesson(
        db_session, school.seed, version, stable_key="1", school_date=MONDAY, start=start, end=end
    )
    await db_session.commit()
    statements: list[str] = []

    def record(_conn, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(test_engine.sync_engine, "before_cursor_execute", record)
    try:
        slots = await _week(db_session, school, class_id=school.seed.class_.id)
    finally:
        event.remove(test_engine.sync_engine, "before_cursor_execute", record)

    assert [slot["block_source"] for slot in slots] == ["planned"]
    group_reads = [row for row in statements if "student_group" in row or "group_lesson" in row]
    assert len(group_reads) == 1


async def _second_subject(db_session, school) -> SimpleNamespace:
    """A second subject of class A whose teacher can replace the planned lesson."""
    seed = school.seed
    subject = models.Subject(
        name="Outra", organization_id=school.org_id, room_type_id=seed.room.room_type_id
    )
    db_session.add(subject)
    await db_session.flush()
    module = models.Module(
        organization_id=school.org_id,
        subject_id=subject.id,
        name="Outro módulo",
        required_minutes=200,
        order=0,
    )
    db_session.add(module)
    await db_session.flush()
    assignment = proposals.CurricularAssignment(
        organization_id=school.org_id,
        school_year_id=seed.year.id,
        class_id=seed.class_.id,
        subject_id=subject.id,
        teacher_id=school.teacher_id,
    )
    db_session.add(assignment)
    await db_session.flush()
    db_session.add(
        occurrences_v1.CurricularRequirement(
            organization_id=school.org_id,
            assignment_id=assignment.id,
            module_id=module.id,
            sequence=1,
            required_minutes=200,
        )
    )
    await db_session.commit()
    return SimpleNamespace(subject_id=subject.id)


async def _absence(db_session, school, hour: int) -> SimpleNamespace:
    """An absence of the Monday 09:00 lesson; a second subject can replace it.

    The published group lesson starts at ``hour`` (school time).
    """
    version = await _published(db_session, school)
    row = (await _rows(db_session, school))[0]
    row.starts_at, row.ends_at = lesson_interval(MONDAY, hour - 1, 50)
    subject_id = (await _second_subject(db_session, school)).subject_id
    lesson = await db_session.scalar(
        select(SchedulerLessonV1).where(SchedulerLessonV1.version_id == version.id)
    )
    db_session.add(
        SchedulerLessonLogV1(
            organization_id=school.org_id,
            school_year_id=school.seed.year.id,
            lesson_id=lesson.id,
            status="OCCURRENCE",
            logged_by_membership_id=school.seed.membership.id,
            logged_at=MOMENT,
            created_at=MOMENT,
            updated_at=MOMENT,
        )
    )
    await db_session.commit()
    item = (await occurrences_v1.list_occurrences(db_session, school.org_id))["items"][0]
    return SimpleNamespace(row=row, subject_id=subject_id, occurrence_id=item["id"])


async def _diagnostics(db_session, school, absence) -> dict:
    """Diagnostics of the group teacher as substitute."""
    diagnostics = await occurrences_v1.get_substitute_diagnostics(
        db_session, school.org_id, absence.occurrence_id
    )
    return next(row for row in diagnostics["candidates"] if row["teacher_id"] == school.teacher_id)


@pytest.mark.parametrize("hour", [9, 11])
async def test_the_group_teacher_cannot_substitute_only_during_the_group_lesson(db_session, hour):
    school = await _school(db_session, f"busy{hour}")

    candidate = await _diagnostics(db_session, school, await _absence(db_session, school, hour))

    codes = {row["code"] for row in candidate["exclusions"]}
    assert codes == ({"schedule_conflict"} if hour == 9 else set()), candidate["exclusions"]


async def _other_teacher(db_session, school) -> int:
    teacher = await create_teacher_profile(
        db_session, organization_id=school.org_id, name="Outro professor"
    )
    return teacher.id


async def _in_the_only_computer_room(db_session, school, absence) -> None:
    seed = school.seed
    room = models.Room(
        name="Sala Computadores",
        capacity=30,
        computers=30,
        organization_id=school.org_id,
        room_type_id=seed.room.room_type_id,
        building_id=seed.room.building_id,
    )
    db_session.add(room)
    await db_session.flush()
    seed.room.capacity = 10
    (await db_session.get(models.Subject, absence.subject_id)).requires_computers = True
    absence.row.room_id = room.id
    absence.row.teacher_id = await _other_teacher(db_session, school)


async def _in_another_building(db_session, school, absence) -> None:
    building = models.SchoolBuilding(
        organization_id=school.org_id, name="Polo", code="PL", sort_order=1
    )
    db_session.add(building)
    await db_session.flush()
    (await db_session.get(models.Room, school.room_id)).building_id = building.id


async def _rule(db_session, school, kind: str, target: dict, params: dict) -> None:
    db_session.add(
        models.SchoolRule(
            organization_id=school.org_id,
            kind=kind,
            strength="HARD",
            params=params,
            target_count=1,
            targets=[models.SchoolRuleTarget(organization_id=school.org_id, **target)],
        )
    )


async def _weekly_hours(db_session, school, absence) -> None:
    target = {"teacher_id": school.teacher_id}
    limit = {"min_minutes": 0, "max_minutes": 50}
    await _rule(db_session, school, "TEACHER_HOURS", target, limit)


async def _days_of_the_week(db_session, school, absence) -> None:
    absence.row.starts_at += timedelta(days=1)
    absence.row.ends_at += timedelta(days=1)
    target = {"teacher_id": school.teacher_id}
    await _rule(db_session, school, "TEACHER_DAYS", target, {"max_days": 1})


async def _simultaneous(db_session, school, absence) -> None:
    group = await db_session.get(models.StudentGroup, school.group_id)
    group.subject_id = absence.subject_id
    absence.row.teacher_id = await _other_teacher(db_session, school)
    target = {"subject_id": absence.subject_id}
    await _rule(db_session, school, "MAX_SIMULTANEOUS", target, {"max_teachers": 1})


@pytest.mark.parametrize(
    ("arrange", "hour", "code"),
    [
        (_in_the_only_computer_room, 9, "room_mismatch"),
        (_in_another_building, 10, "travel"),
        (_weekly_hours, 11, "school_rule"),
        (_days_of_the_week, 11, "school_rule"),
        (_simultaneous, 9, "school_rule"),
    ],
)
async def test_a_group_lesson_counts_for_the_substitute(db_session, arrange, hour, code):
    school = await _school(db_session, arrange.__name__)
    absence = await _absence(db_session, school, hour)
    await arrange(db_session, school, absence)
    await db_session.commit()

    candidate = await _diagnostics(db_session, school, absence)

    assert {row["code"] for row in candidate["exclusions"]} == {code}, candidate["exclusions"]
    # The same school without the group lesson: nothing else refuses the candidate.
    await db_session.delete(absence.row)
    await db_session.commit()
    candidate = await _diagnostics(db_session, school, absence)
    assert candidate["eligible"] is True, candidate["exclusions"]


async def test_a_room_of_published_group_lessons_is_never_lost(async_client, db_session):
    school = await _school(db_session, "room")
    version = await _published(db_session, school)
    group = await db_session.get(models.StudentGroup, school.group_id)
    group.room_id = school.seed.room.id  # the group moved; its published lessons did not
    await db_session.commit()

    async def delete():
        return await async_client.delete(
            f"{settings.API_V1_STR}/rooms/{school.room_id}",
            headers={"Authorization": "Bearer test_s22_room"},
        )

    blocked = await delete()
    assert blocked.status_code == 409, blocked.text

    version.status = "SUPERSEDED"
    await db_session.commit()
    removed = await delete()

    # As for ordinary lessons of an old version: archived, because it has history.
    assert removed.status_code == 200, removed.text
    room = await db_session.get(models.Room, school.room_id, populate_existing=True)
    assert room.is_archived is True


@pytest.mark.parametrize("group_hour", [None, 9])
async def test_a_day_swap_keeps_off_the_stored_hour_of_a_group(db_session, group_hour):
    """The lesson of 21 September swaps to 9 September, inside the stability window."""
    school = await _school(db_session, f"swap{group_hour}")
    seed = school.seed
    await set_stability_window(db_session, seed, 6)
    db_session.add_all(
        models.Timeslot(
            organization_id=school.org_id,
            day_of_week=2,
            start_time=time(hour),
            end_time=time(hour, 50),
        )
        for hour in (9, 10)
    )
    source, target = date(2026, 9, 21), date(2026, 9, 9)
    version = await add_version(db_session, seed, approved_at=MOMENT)
    await _publish(db_session, seed, version, {"101": (source, 0)})
    if group_hour is not None:
        start, end = lesson_interval(target, group_hour - 1, 50)
        db_session.add(_group_row(school, version, start, end))
    seed.state.active_schedule_version_id = str(version.id)
    await _add_rule(
        db_session,
        school.org_id,
        [{"teacher_id": seed.assignment.teacher_id}],
        **_swap(source, target),
    )

    bundle = await load_snapshot(
        db_session,
        school.org_id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )

    [moved] = bundle.snapshot.baseline_lessons
    assert (moved.period.school_date, moved.period.start_local) == (
        target,
        time(9) if group_hour is None else time(10),
    )
