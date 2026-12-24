"""Migration 0023: student groups, tenant keys, constraints and deletion (S18)."""

from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from alembic import command
from app import models
from app.core.exceptions import AppError
from app.scheduler.infrastructure.models import SchedulerGroupLessonV1
from app.services import member_service, room_service, subject_service
from tests._support.db_fixtures import (
    _alembic_config,
    create_org_and_user,
    create_teacher_profile,
    get_school_room_type_id,
    sync_test_engine,
)
from tests._support.scheduler_v1 import add_version, lesson_interval, seed_v1_assignment

pytestmark = pytest.mark.postgresql

PREVIOUS_REVISION = "0022_subject_blocks_room_equip"
GROUP_TABLES = ("scheduler_group_lesson_v1", "student_group", "student_group_class")


def test_migration_0023_upgrades_downgrades_and_matches_the_models(clean_database):
    config = _alembic_config()
    command.downgrade(config, PREVIOUS_REVISION)
    try:
        with sync_test_engine.connect() as connection:
            tables = set(inspect(connection).get_table_names(schema="public"))
        assert not tables.intersection(GROUP_TABLES)
        command.upgrade(config, "head")
        with sync_test_engine.connect() as connection:
            flags = sorted(
                tuple(row)
                for row in connection.execute(
                    text(
                        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, p.policyname "
                        "FROM pg_class c JOIN pg_policies p ON p.tablename = c.relname "
                        "WHERE c.relnamespace = 'public'::regnamespace "
                        "AND c.relname = ANY(:tables)"
                    ),
                    {"tables": list(GROUP_TABLES)},
                ).all()
            )
        assert flags == [(table, True, True, "tenant_isolation") for table in GROUP_TABLES]
        command.check(config)
    finally:
        command.upgrade(config, "head")


async def _school(db: AsyncSession, suffix: str) -> SimpleNamespace:
    org, _ = await create_org_and_user(
        db,
        clerk_user_id=f"user_groups_{suffix}",
        clerk_org_id=f"org_groups_{suffix}",
        email=f"groups_{suffix}@test.com",
    )
    room_type_id = await get_school_room_type_id(db, org.id, "Normal")
    teacher = await create_teacher_profile(db, organization_id=org.id, name=f"Prof {suffix}")
    room = models.Room(
        organization_id=org.id, name="Sala G", room_type_id=room_type_id, capacity=30
    )
    subject = models.Subject(organization_id=org.id, name="Inglês", room_type_id=room_type_id)
    course = models.Course(organization_id=org.id, name="Curso", abbreviation="CUR")
    db.add_all([room, subject, course])
    await db.flush()
    building_id = await db.scalar(
        select(models.SchoolBuilding.id).where(models.SchoolBuilding.organization_id == org.id)
    )
    classes = [
        models.Class(
            organization_id=org.id,
            name=name,
            size=20,
            start_year=2026,
            end_year=2029,
            grade_level=10,
            course_id=course.id,
            building_id=building_id,
        )
        for name in ("Turma A", "Turma B")
    ]
    db.add_all(classes)
    await db.flush()
    return SimpleNamespace(org=org, teacher=teacher, room=room, subject=subject, classes=classes)


def _group(school: SimpleNamespace, classes=(), **fields) -> models.StudentGroup:
    organization_id = school.org.id
    values = {
        "name": "Nível 1",
        "teacher_id": school.teacher.id,
        "room_id": school.room.id,
        "subject_id": school.subject.id,
        "weekly_minutes": 100,
        "lessons_per_day": 1,
        "class_count": len(classes),
        **fields,
    }
    return models.StudentGroup(
        organization_id=organization_id,
        classes=[
            models.StudentGroupClass(organization_id=organization_id, **item) for item in classes
        ],
        **values,
    )


async def _rejected(db: AsyncSession, row) -> None:
    with pytest.raises(IntegrityError):
        async with db.begin_nested():
            db.add(row)
            await db.flush()


async def test_check_and_unique_constraints_are_enforced(clean_database, db_session):
    school = await _school(db_session, "checks")
    class_a = school.classes[0].id
    member = {"class_id": class_a, "student_count": 100}
    db_session.add(_group(school, [member], weekly_minutes=2400, lessons_per_day=2))
    await db_session.flush()

    invalid = [
        {"name": "  "},
        {"name": "NÍVEL 1"},
        {"weekly_minutes": 0},
        {"weekly_minutes": 2401},
        {"lessons_per_day": 3},
        {"starts_on": date(2027, 1, 2), "ends_on": date(2027, 1, 1)},
        {"class_count": -1},
    ]
    for fields in invalid:
        await _rejected(db_session, _group(school, **{"name": "Outro", **fields}))
    with pytest.raises(DBAPIError, match="value too long"):
        async with db_session.begin_nested():
            db_session.add(_group(school, name="x" * 121))
            await db_session.flush()
    for classes in (
        [{**member, "student_count": 0}],
        [{**member, "student_count": 101}],
        [member, member],
    ):
        await _rejected(db_session, _group(school, classes, name="Outro"))


async def test_rows_of_another_school_are_refused(clean_database, db_session):
    school_a = await _school(db_session, "a")
    school_b = await _school(db_session, "b")

    for fields in (
        {"teacher_id": school_b.teacher.id},
        {"room_id": school_b.room.id},
        {"subject_id": school_b.subject.id},
    ):
        await _rejected(db_session, _group(school_a, **fields))
    await _rejected(
        db_session,
        _group(school_a, [{"class_id": school_b.classes[0].id, "student_count": 5}]),
    )


async def test_deleting_a_class_removes_its_row_and_keeps_the_count(clean_database, db_session):
    school = await _school(db_session, "deleted_class")
    first, second = school.classes
    group = _group(
        school,
        [{"class_id": first.id, "student_count": 8}, {"class_id": second.id, "student_count": 9}],
    )
    db_session.add(group)
    await db_session.commit()
    group_id, second_id = group.id, second.id

    await db_session.delete(first)
    await db_session.commit()

    db_session.expire_all()
    stored = await db_session.scalar(
        select(models.StudentGroup)
        .where(models.StudentGroup.id == group_id)
        .options(selectinload(models.StudentGroup.classes))
    )
    assert [(row.class_id, row.student_count, row.linked) for row in stored.classes] == [
        (second_id, 9, True)
    ]
    assert stored.class_count == 2


@pytest.mark.parametrize("resource", ["teacher", "room", "subject"])
async def test_the_database_refuses_to_delete_a_used_resource(clean_database, db_session, resource):
    school = await _school(db_session, resource)
    db_session.add(_group(school))
    await db_session.commit()

    with pytest.raises(IntegrityError):
        await db_session.delete(getattr(school, resource))
        await db_session.flush()
    await db_session.rollback()


@pytest.mark.parametrize("resource", ["room", "subject"])
async def test_removal_is_blocked_naming_the_group(clean_database, db_session, resource):
    school = await _school(db_session, resource)
    db_session.add(_group(school))
    await db_session.commit()
    org_id = school.org.id
    remove = {
        "room": lambda: room_service.delete_room(db_session, school.room.id, org_id),
        "subject": lambda: subject_service.delete_subject(db_session, school.subject.id, org_id),
    }[resource]

    with pytest.raises(AppError) as error:
        await remove()

    assert error.value.code == "resource_in_use"
    assert "Grupo Nível 1" in error.value.detail
    assert error.value.public_context == {"resource": resource, "groups": ["Nível 1"]}


async def test_a_teacher_with_a_group_is_kept_not_deleted(clean_database, db_session):
    school = await _school(db_session, "kept_teacher")
    db_session.add(_group(school))
    await db_session.commit()
    org_id, teacher_id = school.org.id, school.teacher.id

    with_history = await member_service._teacher_ids_with_history(db_session, org_id, [teacher_id])
    assert with_history == {teacher_id}

    member = await db_session.scalar(
        select(models.OrganizationMembership)
        .where(models.OrganizationMembership.id == school.teacher.organization_membership_id)
        .options(selectinload(models.OrganizationMembership.teacher_profile))
    )
    await member_service._sync_teacher_profile(
        db_session,
        member,
        capabilities=set(),
        subject_ids=None,
        current_admin=SimpleNamespace(membership_id=None),
    )
    await db_session.flush()

    assert await db_session.scalar(select(models.Teacher.id).where(models.Teacher.id == teacher_id))


async def test_group_lesson_is_bound_to_its_school_and_protects_the_group(
    clean_database, db_session
):
    seed = await seed_v1_assignment(db_session)
    version = await add_version(db_session, seed)
    other = await _school(db_session, "lesson_other")
    group = models.StudentGroup(
        organization_id=seed.organization.id,
        name="Grupo",
        teacher_id=seed.assignment.teacher_id,
        room_id=seed.room.id,
        weekly_minutes=50,
        lessons_per_day=1,
        class_count=0,
    )
    other_group = _group(other)
    db_session.add_all([group, other_group])
    await db_session.flush()
    start, end = lesson_interval(date(2026, 9, 22), 10)

    def lesson(**fields):
        values = {
            "organization_id": seed.organization.id,
            "school_year_id": seed.year.id,
            "version_id": version.id,
            "group_id": group.id,
            "stable_key": "G:1",
            "teacher_id": seed.assignment.teacher_id,
            "room_id": seed.room.id,
            "starts_at": start,
            "ends_at": end,
            **fields,
        }
        return SchedulerGroupLessonV1(**values)

    db_session.add(lesson())
    await db_session.flush()

    for invalid in (
        {"stable_key": "G:1"},
        {"stable_key": " "},
        {"stable_key": "G:2", "ends_at": datetime(2026, 9, 22, 9, tzinfo=UTC)},
        {"stable_key": "G:3", "group_id": other_group.id},
        {"stable_key": "G:4", "teacher_id": other.teacher.id},
        {"stable_key": "G:5", "room_id": other.room.id},
        {"stable_key": "G:6", "version_id": version.id + 999},
    ):
        await _rejected(db_session, lesson(**invalid))
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.delete(group)
