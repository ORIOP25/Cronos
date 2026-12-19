"""Schema, constraint, cascade, RLS, privacy, and Pydantic tests for S5."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, insert, inspect, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from alembic import command
from app import models, schemas
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularRequirement,
    SchedulerClassDeadlineAuthorization,
    SchedulerVersionUnplacedV1,
    SchedulerVersionV1,
)
from scripts.audit_database_integrity import _audit_connection
from scripts.privacy import PRIVACY_TABLES, validate_privacy_table_registry
from tests._support.db_fixtures import _alembic_config, sync_test_engine
from tests._support.scheduler_v1 import add_version, seed_v1_assignment

pytestmark = pytest.mark.postgresql


async def _seed_two_tenants(db_session):
    seed_a = await seed_v1_assignment(
        db_session,
        clerk_user_id="s5_admin_a",
        clerk_org_id="s5_org_a",
        label="2026/27",
    )
    seed_b = await seed_v1_assignment(
        db_session,
        clerk_user_id="s5_admin_b",
        clerk_org_id="s5_org_b",
        label="2026/27",
    )
    version_a = await add_version(db_session, seed_a, status="CANDIDATE", digest="a" * 64)
    await db_session.commit()
    return seed_a, seed_b, version_a


class TestPartialAndDeadlineDatabaseContracts:
    def test_alembic_metadata_and_integrity_audit_pass(self, clean_database):
        config = _alembic_config()
        try:
            command.downgrade(config, "0015_counted_automatically")
        finally:
            command.upgrade(config, "head")
        command.check(config)
        with sync_test_engine.connect() as connection:
            assert _audit_connection(connection) == []
            rls_rows = dict(
                connection.execute(
                    text(
                        """
                        SELECT c.relname, (c.relrowsecurity AND c.relforcerowsecurity)
                        FROM pg_class c
                        JOIN pg_namespace n ON n.oid = c.relnamespace
                        WHERE n.nspname = 'public'
                          AND c.relname IN (
                              'scheduler_version_unplaced_v1',
                              'scheduler_class_deadline_authorization'
                          )
                        """
                    )
                ).all()
            )
            assert rls_rows == {
                "scheduler_version_unplaced_v1": True,
                "scheduler_class_deadline_authorization": True,
            }

            inspector = inspect(connection)
            unplaced_indexes = {
                idx["name"]: tuple(idx["column_names"])
                for idx in inspector.get_indexes("scheduler_version_unplaced_v1", schema="public")
            }
            assert ("organization_id", "version_id") in unplaced_indexes.values()

    @pytest.mark.parametrize("bad_minutes", [0, -60])
    async def test_unplaced_check_constraint_rejects_non_positive_minutes(
        self, db_session, bad_minutes: int
    ):
        seed_a, _, version_a = await _seed_two_tenants(db_session)

        with pytest.raises(IntegrityError):
            async with db_session.begin_nested():
                db_session.add(
                    SchedulerVersionUnplacedV1(
                        organization_id=seed_a.organization.id,
                        school_year_id=seed_a.year.id,
                        version_id=version_a.id,
                        assignment_id=seed_a.assignment.id,
                        teaching_unit_key=f"A:{seed_a.assignment.id}",
                        module_id=seed_a.module.id,
                        unplaced_minutes=bad_minutes,
                        cause_code="INSUFFICIENT_TIME",
                    )
                )
                await db_session.flush()

    async def test_unplaced_unique_cascade_and_restrict_constraints(self, db_session):
        seed_a, _, version_a = await _seed_two_tenants(db_session)

        row = SchedulerVersionUnplacedV1(
            organization_id=seed_a.organization.id,
            school_year_id=seed_a.year.id,
            version_id=version_a.id,
            assignment_id=seed_a.assignment.id,
            teaching_unit_key="J:1:0",
            module_id=seed_a.module.id,
            unplaced_minutes=120,
            cause_code="INSUFFICIENT_TIME",
        )
        db_session.add(row)
        await db_session.flush()

        with pytest.raises(IntegrityError) as dup_exc:
            async with db_session.begin_nested():
                db_session.add(
                    SchedulerVersionUnplacedV1(
                        organization_id=seed_a.organization.id,
                        school_year_id=seed_a.year.id,
                        version_id=version_a.id,
                        assignment_id=seed_a.assignment.id,
                        teaching_unit_key="J:1:0",
                        module_id=seed_a.module.id,
                        unplaced_minutes=60,
                        cause_code="INSUFFICIENT_TIME",
                    )
                )
                await db_session.flush()
        assert "uq_scheduler_version_unplaced_v1_item" in str(dup_exc.value)

        # Same (org, version, assignment, module) with a distinct teaching_unit_key is allowed
        # (e.g. joint unit J:1:0 + trailing class unit D:<asg>:0 on the same module).
        db_session.add(
            SchedulerVersionUnplacedV1(
                organization_id=seed_a.organization.id,
                school_year_id=seed_a.year.id,
                version_id=version_a.id,
                assignment_id=seed_a.assignment.id,
                teaching_unit_key=f"D:{seed_a.assignment.id}:0",
                module_id=seed_a.module.id,
                unplaced_minutes=60,
                cause_code="INSUFFICIENT_TIME",
            )
        )
        await db_session.flush()
        distinct_units = (
            await db_session.scalars(
                select(SchedulerVersionUnplacedV1.teaching_unit_key).where(
                    SchedulerVersionUnplacedV1.version_id == version_a.id
                )
            )
        ).all()
        assert set(distinct_units) == {"J:1:0", f"D:{seed_a.assignment.id}:0"}

        # Clear pre-existing child rows so RESTRICT asserts our new FKs specifically.
        await db_session.execute(
            delete(CurricularRequirement).where(
                CurricularRequirement.assignment_id == seed_a.assignment.id
            )
        )
        await db_session.execute(
            delete(models.class_subject_module).where(
                models.class_subject_module.c.module_id == seed_a.module.id
            )
        )
        await db_session.flush()

        with pytest.raises(IntegrityError) as assignment_exc:
            async with db_session.begin_nested():
                await db_session.execute(
                    delete(CurricularAssignment).where(
                        CurricularAssignment.id == seed_a.assignment.id
                    )
                )
                await db_session.flush()
        assert "fk_scheduler_version_unplaced_v1_assignment" in str(assignment_exc.value)

        with pytest.raises(IntegrityError) as module_exc:
            async with db_session.begin_nested():
                await db_session.execute(
                    delete(models.Module).where(models.Module.id == seed_a.module.id)
                )
                await db_session.flush()
        assert "fk_scheduler_version_unplaced_v1_module" in str(module_exc.value)

        await db_session.execute(
            delete(SchedulerVersionV1).where(SchedulerVersionV1.id == version_a.id)
        )
        await db_session.flush()
        remaining = await db_session.scalar(
            select(SchedulerVersionUnplacedV1.id).where(
                SchedulerVersionUnplacedV1.version_id == version_a.id
            )
        )
        assert remaining is None

    async def test_unplaced_rls_isolation(self, db_session, runtime_db_session):
        seed_a, seed_b, version_a = await _seed_two_tenants(db_session)
        version_a2 = await add_version(db_session, seed_a, status="CANDIDATE", digest="b" * 64)
        await db_session.commit()

        await runtime_db_session.execute(
            text("SELECT set_config('app.current_organization_id', :org, true)"),
            {"org": str(seed_a.organization.id)},
        )
        await runtime_db_session.execute(
            insert(SchedulerVersionUnplacedV1).values(
                organization_id=seed_a.organization.id,
                school_year_id=seed_a.year.id,
                version_id=version_a.id,
                assignment_id=seed_a.assignment.id,
                teaching_unit_key=f"A:{seed_a.assignment.id}",
                module_id=seed_a.module.id,
                unplaced_minutes=90,
                cause_code="INSUFFICIENT_TIME",
            )
        )
        visible_to_a = (await runtime_db_session.scalars(select(SchedulerVersionUnplacedV1))).all()
        assert len(visible_to_a) == 1

        await runtime_db_session.execute(
            text("SELECT set_config('app.current_organization_id', :org, true)"),
            {"org": str(seed_b.organization.id)},
        )
        visible_to_b = (await runtime_db_session.scalars(select(SchedulerVersionUnplacedV1))).all()
        assert visible_to_b == []

        with pytest.raises(DBAPIError) as exc_info:
            await runtime_db_session.execute(
                insert(SchedulerVersionUnplacedV1).values(
                    organization_id=seed_a.organization.id,
                    school_year_id=seed_a.year.id,
                    version_id=version_a2.id,
                    assignment_id=seed_a.assignment.id,
                    teaching_unit_key=f"A:{seed_a.assignment.id}",
                    module_id=seed_a.module.id,
                    unplaced_minutes=50,
                    cause_code="INSUFFICIENT_TIME",
                )
            )
            await runtime_db_session.flush()
        assert not isinstance(exc_info.value, IntegrityError)
        assert "row-level security policy" in str(exc_info.value).lower()

    async def test_deadline_auth_unique_and_class_cascade(self, db_session):
        seed_a, _, _ = await _seed_two_tenants(db_session)
        extra_class = models.Class(
            name="10B",
            size=20,
            start_year=2026,
            end_year=2029,
            grade_level=10,
            course_id=seed_a.course.id,
            organization_id=seed_a.organization.id,
        )
        db_session.add(extra_class)
        await db_session.flush()

        auth = SchedulerClassDeadlineAuthorization(
            organization_id=seed_a.organization.id,
            school_year_id=seed_a.year.id,
            class_id=extra_class.id,
            authorized_by_membership_id=seed_a.membership.id,
        )
        db_session.add(auth)
        await db_session.flush()

        with pytest.raises(IntegrityError):
            async with db_session.begin_nested():
                db_session.add(
                    SchedulerClassDeadlineAuthorization(
                        organization_id=seed_a.organization.id,
                        school_year_id=seed_a.year.id,
                        class_id=extra_class.id,
                        authorized_by_membership_id=seed_a.membership.id,
                    )
                )
                await db_session.flush()

        await db_session.execute(delete(models.Class).where(models.Class.id == extra_class.id))
        await db_session.flush()

        remaining = await db_session.scalar(
            select(SchedulerClassDeadlineAuthorization.id).where(
                SchedulerClassDeadlineAuthorization.class_id == extra_class.id
            )
        )
        assert remaining is None

    async def test_deadline_auth_rls_isolation(self, db_session, runtime_db_session):
        seed_a, seed_b, _ = await _seed_two_tenants(db_session)
        extra_class_a = models.Class(
            name="10C",
            size=20,
            start_year=2026,
            end_year=2029,
            grade_level=10,
            course_id=seed_a.course.id,
            organization_id=seed_a.organization.id,
        )
        db_session.add(extra_class_a)
        await db_session.commit()

        await runtime_db_session.execute(
            text("SELECT set_config('app.current_organization_id', :org, true)"),
            {"org": str(seed_a.organization.id)},
        )
        await runtime_db_session.execute(
            insert(SchedulerClassDeadlineAuthorization).values(
                organization_id=seed_a.organization.id,
                school_year_id=seed_a.year.id,
                class_id=seed_a.class_.id,
                authorized_by_membership_id=seed_a.membership.id,
            )
        )
        visible_to_a = (
            await runtime_db_session.scalars(select(SchedulerClassDeadlineAuthorization))
        ).all()
        assert len(visible_to_a) == 1

        await runtime_db_session.execute(
            text("SELECT set_config('app.current_organization_id', :org, true)"),
            {"org": str(seed_b.organization.id)},
        )
        visible_to_b = (
            await runtime_db_session.scalars(select(SchedulerClassDeadlineAuthorization))
        ).all()
        assert visible_to_b == []

        with pytest.raises(DBAPIError) as exc_info:
            await runtime_db_session.execute(
                insert(SchedulerClassDeadlineAuthorization).values(
                    organization_id=seed_a.organization.id,
                    school_year_id=seed_a.year.id,
                    class_id=extra_class_a.id,
                    authorized_by_membership_id=seed_a.membership.id,
                )
            )
            await runtime_db_session.flush()
        assert not isinstance(exc_info.value, IntegrityError)
        assert "row-level security policy" in str(exc_info.value).lower()


def test_privacy_registry_covers_new_tables():
    validate_privacy_table_registry()
    assert PRIVACY_TABLES["scheduler_version_unplaced_v1"] == "delete"
    assert PRIVACY_TABLES["scheduler_class_deadline_authorization"] == "delete"


def test_schemas_backward_compatibility_and_deadline_validation():
    now = datetime.now(UTC)
    legacy = schemas.SchedulerV1ProposalRead(
        proposal_id=1,
        status="PENDING",
        created_at=now,
        policy_version="quality-v1",
    )
    assert legacy.result_code is None
    assert legacy.unplaced_total_minutes == 0
    assert legacy.unplaced_modules == []
    assert legacy.incomplete_class_ids == []
    assert legacy.extra_school_days_by_class == {}

    partial = schemas.SchedulerV1ProposalRead(
        proposal_id=2,
        status="PENDING",
        created_at=now,
        policy_version="quality-v1",
        result_code="PARTIAL",
        unplaced_total_minutes=120,
        unplaced_modules=[
            schemas.SchedulerV1UnplacedItemRead(
                assignment_id=10,
                teaching_unit_key="A:10",
                class_id=20,
                class_name="10A",
                course_id=30,
                subject_id=40,
                subject_name="Matemática",
                teacher_id=50,
                teacher_name="Ana Silva",
                module_id=60,
                module_name="M1",
                unplaced_minutes=120,
                cause_code="INSUFFICIENT_TIME",
            )
        ],
        incomplete_class_ids=[20],
        extra_school_days_by_class={20: 4},
    )
    assert partial.result_code == "PARTIAL"
    assert partial.unplaced_total_minutes == 120
    assert len(partial.unplaced_modules) == 1
    assert partial.extra_school_days_by_class == {20: 4}

    with pytest.raises(ValidationError):
        schemas.SchedulerDeadlineAuthorizationCreate(class_ids=[])

    create_payload = schemas.SchedulerDeadlineAuthorizationCreate(class_ids=[20, 21])
    assert create_payload.class_ids == [20, 21]

    auth_list = schemas.SchedulerDeadlineAuthorizationListRead(
        items=[
            schemas.SchedulerDeadlineAuthorizationRead(
                id=1,
                school_year_id=2,
                class_id=20,
                class_name="10A",
                authorized_by_membership_id=5,
                authorized_by_name="Diretor",
                authorized_at=now,
            )
        ]
    )
    assert len(auth_list.items) == 1
