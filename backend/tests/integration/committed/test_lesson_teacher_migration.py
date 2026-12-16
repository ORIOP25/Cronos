"""Contract for the 0013_class_module_values migration.

Each test returns the schema to ``head`` in a ``finally`` block so a failure
never leaves the shared test database on an intermediate revision.
"""

from datetime import date

import pytest
from sqlalchemy import inspect, text

from alembic import command
from tests._support.db_fixtures import (
    _alembic_config,
    create_teacher_profile,
    sync_test_engine,
)
from tests._support.scheduler_v1 import (
    add_lesson,
    add_version,
    lesson_interval,
    seed_generatable_school,
)

pytestmark = pytest.mark.postgresql

PREVIOUS_REVISION = "0012_teacher_process_switches"
NULLABLE_REVISION = "0013_class_module_values"


def _constraint(connection, name: str):
    return connection.execute(
        text(
            "SELECT condeferrable, condeferred, pg_get_constraintdef(oid) "
            "FROM pg_constraint WHERE conname = :name"
        ),
        {"name": name},
    ).one_or_none()


def test_models_match_the_migrated_schema(clean_database):
    config = _alembic_config()
    command.upgrade(config, "head")
    command.check(config)


def test_the_new_columns_are_optional_and_the_constraints_follow_the_spec(clean_database):
    with sync_test_engine.connect() as connection:
        inspector = inspect(connection)
        lesson = {c["name"]: c for c in inspector.get_columns("scheduler_lesson_v1")}
        module = {c["name"]: c for c in inspector.get_columns("class_subject_module")}
        assert lesson["teacher_id"]["nullable"] is False
        for name in ("teacher_id", "required_minutes", "order"):
            assert module[name]["nullable"] is True

        assert _constraint(connection, "uq_curricular_assignment_class_subject") is None
        assigned = _constraint(connection, "uq_curricular_assignment_class_subject_teacher")
        assert "teacher_id" in assigned[2]
        sequence = _constraint(connection, "uq_curricular_requirement_sequence")
        assert (sequence[0], sequence[1]) == (True, True)

        grants = connection.execute(
            text(
                "SELECT has_table_privilege('cronos_app', 'public.class_subject_module', 'UPDATE')"
            )
        ).scalar_one()
        assert grants is True


async def test_upgrade_records_the_assignment_teacher_on_existing_lessons(db_session):
    seed = await seed_generatable_school(db_session)
    version = await add_version(db_session, seed, status="ACTIVE", digest="d" * 64)
    week = date(2026, 9, 21)
    start, end = lesson_interval(week, 9)
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="lesson:1",
        school_date=week,
        start=start,
        end=end,
    )
    teacher_id = seed.assignment.teacher_id
    await db_session.commit()
    await db_session.close()

    config = _alembic_config()
    try:
        command.downgrade(config, NULLABLE_REVISION)
        with sync_test_engine.begin() as connection:
            connection.execute(text("UPDATE public.scheduler_lesson_v1 SET teacher_id = NULL"))
        command.upgrade(config, "head")
        with sync_test_engine.connect() as connection:
            recorded = (
                connection.execute(
                    text("SELECT DISTINCT teacher_id FROM public.scheduler_lesson_v1")
                )
                .scalars()
                .all()
            )
        assert recorded == [teacher_id]
    finally:
        command.upgrade(config, "head")


async def test_downgrade_refuses_when_a_class_subject_has_two_teachers(db_session):
    seed = await seed_generatable_school(db_session)
    other = await create_teacher_profile(
        db_session, organization_id=seed.organization.id, name="Prof. B"
    )
    await db_session.execute(
        text(
            "INSERT INTO public.curricular_assignment("
            "organization_id, school_year_id, class_id, subject_id, teacher_id) "
            "SELECT organization_id, school_year_id, class_id, subject_id, :teacher "
            "FROM public.curricular_assignment WHERE id = :assignment"
        ),
        {"teacher": other.id, "assignment": seed.assignment.id},
    )
    await db_session.commit()
    await db_session.close()

    config = _alembic_config()
    try:
        with pytest.raises(RuntimeError, match="more than one teacher"):
            command.downgrade(config, PREVIOUS_REVISION)
    finally:
        command.upgrade(config, "head")
