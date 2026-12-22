"""Migration 0020, tenant keys, constraints and target deletion (F4-D18, F4-R27, F4-R47)."""

import json
import zipfile
from datetime import date, time

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from alembic import command
from app import models
from app.scheduler.domain import school_rules as domain
from scripts.privacy import _load_export_from_session, _write_export
from tests._support.db_fixtures import (
    _alembic_config,
    create_org_and_user,
    create_teacher_profile,
    sync_test_engine,
)

pytestmark = pytest.mark.postgresql

PREVIOUS_REVISION = "0019_roles_meetings_directors"
RULE_TABLES = ("school_rule", "school_rule_target")


def test_migration_0020_upgrades_downgrades_and_matches_the_models(clean_database):
    config = _alembic_config()
    command.downgrade(config, PREVIOUS_REVISION)
    try:
        with sync_test_engine.connect() as connection:
            tables = set(inspect(connection).get_table_names(schema="public"))
        assert not tables.intersection(RULE_TABLES)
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
                    {"tables": list(RULE_TABLES)},
                ).all()
            )
        assert flags == [(table, True, True, "tenant_isolation") for table in RULE_TABLES]
        command.check(config)
    finally:
        command.upgrade(config, "head")


async def _school(db: AsyncSession, suffix: str) -> models.Organization:
    org, _ = await create_org_and_user(
        db,
        clerk_user_id=f"user_rules_{suffix}",
        clerk_org_id=f"org_rules_{suffix}",
        email=f"rules_{suffix}@test.com",
    )
    return org


async def _class(db: AsyncSession, organization_id: int) -> models.Class:
    building_id = await db.scalar(
        select(models.SchoolBuilding.id).where(
            models.SchoolBuilding.organization_id == organization_id
        )
    )
    course = models.Course(organization_id=organization_id, name="Curso", abbreviation="CUR")
    db.add(course)
    await db.flush()
    school_class = models.Class(
        organization_id=organization_id,
        name="Turma B",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=course.id,
        building_id=building_id,
    )
    db.add(school_class)
    await db.flush()
    return school_class


def _rule(organization_id: int, targets=(), **fields) -> models.SchoolRule:
    values = {"kind": "UNAVAILABLE", "strength": "HARD", "target_count": len(targets), **fields}
    return models.SchoolRule(
        organization_id=organization_id,
        targets=[
            models.SchoolRuleTarget(organization_id=organization_id, **target) for target in targets
        ],
        **values,
    )


async def _rejected(db: AsyncSession, row) -> None:
    with pytest.raises(IntegrityError):
        async with db.begin_nested():
            db.add(row)
            await db.flush()


async def test_f4_r27_target_of_another_school_is_refused(clean_database, db_session):
    school_a = await _school(db_session, "a")
    school_b = await _school(db_session, "b")
    teacher_b = await create_teacher_profile(db_session, organization_id=school_b.id, name="B")

    await _rejected(db_session, _rule(school_a.id, [{"teacher_id": teacher_b.id}]))


async def test_check_constraints_are_enforced(clean_database, db_session):
    org = await _school(db_session, "checks")
    teacher = await create_teacher_profile(db_session, organization_id=org.id, name="Checks")
    school_class = await _class(db_session, org.id)
    target = {"teacher_id": teacher.id}

    db_session.add_all([_rule(org.id), _rule(org.id, [target])])
    await db_session.flush()

    invalid = [
        {"strength": "SOFT"},
        {"status": "ENDED"},
        {"kind": "LUNCH"},
        {"starts_on": date(2027, 1, 2), "ends_on": date(2027, 1, 1)},
        {"start_time": time(9)},
        {"start_time": time(10), "end_time": time(9)},
        {"repeat_weeks": 3},
        {"repeat_weeks": 2},
        {"target_count": -1},
    ]
    for fields in invalid:
        await _rejected(db_session, _rule(org.id, **fields))
    for targets in (
        [{}],
        [{**target, "class_id": school_class.id}],
        [target, {**target, "role": "EXCEPT"}],
        [{**target, "role": "MAYBE"}],
    ):
        await _rejected(db_session, _rule(org.id, targets))


async def test_f4_r47_deleting_a_target_keeps_the_rule_to_confirm(clean_database, db_session):
    org = await _school(db_session, "deleted_target")
    teacher = await create_teacher_profile(db_session, organization_id=org.id, name="A")
    school_class = await _class(db_session, org.id)
    rule = _rule(org.id, [{"teacher_id": teacher.id}, {"class_id": school_class.id}])
    db_session.add(rule)
    await db_session.commit()
    org_id, rule_id, teacher_id = org.id, rule.id, teacher.id

    await db_session.delete(school_class)
    await db_session.commit()

    db_session.expire_all()
    stored = await db_session.scalar(
        select(models.SchoolRule)
        .where(models.SchoolRule.organization_id == org_id, models.SchoolRule.id == rule_id)
        .options(selectinload(models.SchoolRule.targets))
    )
    assert [(target.teacher_id, target.class_id) for target in stored.targets] == [
        (teacher_id, None)
    ]
    assert stored.target_count == 2
    rule_value = domain.SchoolRule(
        kind=domain.RuleKind(stored.kind),
        status=domain.RuleStatus(stored.status),
        targets=(domain.RuleTarget(domain.TargetKind.TEACHER, teacher_id),),
        target_count=stored.target_count,
    )
    assert domain.effective_status(rule_value) is domain.RuleStatus.TO_CONFIRM
    assert domain.in_force_on(rule_value, date(2027, 1, 4)) is False

    await db_session.delete(stored)
    await db_session.commit()
    assert (await db_session.scalars(select(models.SchoolRuleTarget.id))).all() == []


async def test_privacy_export_writes_a_timed_rule(clean_database, db_session, tmp_path):
    org = await _school(db_session, "export")
    db_session.add(_rule(org.id, start_time=time(9), end_time=time(10, 30)))
    await db_session.commit()
    output = tmp_path / "export.zip"

    _write_export(output, await _load_export_from_session(db_session, org.id))

    with zipfile.ZipFile(output) as archive:
        member = next(name for name in archive.namelist() if name.endswith("school_rule.json"))
        (stored,) = json.loads(archive.read(member))
    assert (stored["start_time"], stored["end_time"]) == ("09:00:00", "10:30:00")
