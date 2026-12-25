"""Contract for migration 0025_drop_constraint (S25).

Migration 0024 emptied the old ``constraint`` table. This migration refuses to
drop it while it still has rows, and drops the table and its enum type when it
is empty. The downgrade restores the exact catalog it had at 0024. Each test
returns the schema to ``head`` in a ``finally`` block.
"""

from uuid import uuid4

import pytest
from sqlalchemy import text

from alembic import command
from tests._support.db_fixtures import _alembic_config, sync_test_engine

pytestmark = pytest.mark.postgresql

PREVIOUS_REVISION = "0024_convert_constraints"
REVISION = "0025_drop_constraint"


def _table_exists(connection) -> bool:
    return bool(
        connection.scalar(
            text("SELECT to_regclass(:name) IS NOT NULL"), {"name": 'public."constraint"'}
        )
    )


def _sequence_exists(connection) -> bool:
    return bool(
        connection.scalar(text("SELECT to_regclass('public.constraint_id_seq') IS NOT NULL"))
    )


def _enum_catalog(connection) -> dict | None:
    rows = connection.execute(
        text(
            """
            SELECT r.rolname, e.enumlabel
            FROM pg_type t
            JOIN pg_namespace n ON n.oid = t.typnamespace
            JOIN pg_roles r ON r.oid = t.typowner
            JOIN pg_enum e ON e.enumtypid = t.oid
            WHERE n.nspname = 'public' AND t.typname = 'constrainttype'
            ORDER BY e.enumsortorder
            """
        )
    ).all()
    if not rows:
        return None
    return {"owner": rows[0][0], "labels": tuple(label for _owner, label in rows)}


def _sequence_catalog(connection) -> dict | None:
    if not _sequence_exists(connection):
        return None
    row = connection.execute(
        text(
            """
            SELECT format_type(s.seqtypid, NULL), r.rolname
            FROM pg_sequence s
            JOIN pg_class c ON c.oid = s.seqrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_roles r ON r.oid = c.relowner
            WHERE n.nspname = 'public' AND c.relname = 'constraint_id_seq'
            """
        )
    ).one()
    grants = tuple(
        tuple(grant)
        for grant in connection.execute(
            text(
                """
                SELECT COALESCE(r.rolname, 'PUBLIC'), acl.privilege_type
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                CROSS JOIN LATERAL aclexplode(
                    COALESCE(c.relacl, acldefault('S', c.relowner))
                ) acl
                LEFT JOIN pg_roles r ON r.oid = acl.grantee
                WHERE n.nspname = 'public'
                  AND c.relname = 'constraint_id_seq'
                  AND c.relkind = 'S'
                ORDER BY 1, 2
                """
            )
        ).all()
    )
    return {"type": row[0], "owner": row[1], "grants": grants}


def _constraint_catalog(connection) -> dict | None:
    if not _table_exists(connection):
        return None
    columns = tuple(
        tuple(column)
        for column in connection.execute(
            text(
                """
                SELECT a.attname,
                       format_type(a.atttypid, a.atttypmod),
                       a.attnotnull,
                       pg_get_expr(d.adbin, d.adrelid),
                       a.attnum
                FROM pg_attribute a
                LEFT JOIN pg_attrdef d
                  ON d.adrelid = a.attrelid AND d.adnum = a.attnum
                WHERE a.attrelid = 'public."constraint"'::regclass
                  AND a.attnum > 0
                  AND NOT a.attisdropped
                ORDER BY a.attnum
                """
            )
        ).all()
    )
    constraints = tuple(
        tuple(constraint)
        for constraint in connection.execute(
            text(
                """
                SELECT conname, contype, pg_get_constraintdef(oid)
                FROM pg_constraint
                WHERE conrelid = 'public."constraint"'::regclass
                ORDER BY conname
                """
            )
        ).all()
    )
    indexes = tuple(
        tuple(index)
        for index in connection.execute(
            text(
                "SELECT indexname, indexdef FROM pg_indexes "
                "WHERE schemaname = 'public' AND tablename = 'constraint' "
                "ORDER BY indexname"
            )
        ).all()
    )
    policies = tuple(
        tuple(policy)
        for policy in connection.execute(
            text(
                "SELECT policyname, permissive, roles::text, cmd, qual, with_check "
                "FROM pg_policies "
                "WHERE schemaname = 'public' AND tablename = 'constraint' "
                "ORDER BY policyname"
            )
        ).all()
    )
    grants = tuple(
        tuple(grant)
        for grant in connection.execute(
            text(
                """
                SELECT COALESCE(r.rolname, 'PUBLIC'), acl.privilege_type
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                CROSS JOIN LATERAL aclexplode(
                    COALESCE(c.relacl, acldefault('r', c.relowner))
                ) acl
                LEFT JOIN pg_roles r ON r.oid = acl.grantee
                WHERE n.nspname = 'public'
                  AND c.relname = 'constraint'
                  AND c.relkind = 'r'
                ORDER BY 1, 2
                """
            )
        ).all()
    )
    table = connection.execute(
        text(
            """
            SELECT o.rolname, c.relrowsecurity, c.relforcerowsecurity
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_roles o ON o.oid = c.relowner
            WHERE n.nspname = 'public'
              AND c.relname = 'constraint'
              AND c.relkind = 'r'
            """
        )
    ).one()
    return {
        "columns": columns,
        "constraints": constraints,
        "indexes": indexes,
        "policies": policies,
        "table": tuple(table),
        "grants": grants,
        "sequence": _sequence_catalog(connection),
    }


def _insert_teacher(connection, marker: str) -> tuple[int, int]:
    organization_id = connection.execute(
        text(
            "INSERT INTO public.organization(name, clerk_org_id, plan_status) "
            "VALUES (:name, :clerk_org_id, 'active') RETURNING id"
        ),
        {"name": f"S25 {marker}", "clerk_org_id": f"s25-{marker}"},
    ).scalar_one()
    user_id = connection.execute(
        text(
            'INSERT INTO public."user"(email, name, created_at, updated_at) '
            "VALUES (:email, :name, now(), now()) RETURNING id"
        ),
        {"email": f"{marker}@example.test", "name": marker},
    ).scalar_one()
    membership_id = connection.execute(
        text(
            "INSERT INTO public.organization_membership("
            "organization_id, account_id, organization_display_name, lifecycle_status, "
            "access_status, teacher_access_mode, can_admin, can_teach, lock_version, "
            "created_at, updated_at) VALUES (:org, :account, :name, 'active', 'active', "
            "'platform', false, true, 0, now(), now()) RETURNING id"
        ),
        {"org": organization_id, "account": user_id, "name": marker},
    ).scalar_one()
    teacher_id = connection.execute(
        text(
            "INSERT INTO public.teacher(organization_id, organization_membership_id) "
            "VALUES (:org, :membership) RETURNING id"
        ),
        {"org": organization_id, "membership": membership_id},
    ).scalar_one()
    return organization_id, teacher_id


def test_upgrade_drops_the_empty_table_sequence_and_enum(clean_database):
    config = _alembic_config()
    try:
        command.downgrade(config, PREVIOUS_REVISION)
        with sync_test_engine.connect() as connection:
            assert _table_exists(connection)
            assert _sequence_exists(connection)
            assert _enum_catalog(connection) is not None

        command.upgrade(config, REVISION)

        with sync_test_engine.connect() as connection:
            assert not _table_exists(connection)
            assert not _sequence_exists(connection)
            assert _enum_catalog(connection) is None
    finally:
        command.upgrade(config, "head")


def test_upgrade_refuses_when_the_table_has_rows(clean_database):
    config = _alembic_config()
    marker = uuid4().hex[:8]
    try:
        command.downgrade(config, PREVIOUS_REVISION)
        with sync_test_engine.begin() as connection:
            organization_id, teacher_id = _insert_teacher(connection, marker)
            constraint_id = connection.execute(
                text(
                    'INSERT INTO public."constraint"'
                    "(organization_id, rule_type, teacher_id, day_of_week) "
                    "VALUES (:org, 'teacher_unavailable', :teacher, 0) RETURNING id"
                ),
                {"org": organization_id, "teacher": teacher_id},
            ).scalar_one()

        with pytest.raises(RuntimeError, match="1 row"):
            command.upgrade(config, REVISION)

        with sync_test_engine.connect() as connection:
            assert _table_exists(connection)
            assert _enum_catalog(connection) is not None
            rows = connection.execute(
                text(
                    "SELECT id, organization_id, rule_type::text, teacher_id, day_of_week "
                    'FROM public."constraint"'
                )
            ).all()
            assert [tuple(row) for row in rows] == [
                (constraint_id, organization_id, "teacher_unavailable", teacher_id, 0)
            ]
            assert (
                connection.scalar(text("SELECT version_num FROM alembic_version"))
                == PREVIOUS_REVISION
            )
    finally:
        with sync_test_engine.begin() as connection:
            if _table_exists(connection):
                connection.execute(text('DELETE FROM public."constraint"'))
        command.upgrade(config, "head")


def test_downgrade_restores_the_0024_catalog(clean_database):
    config = _alembic_config()
    try:
        # From the first migration, so that the table is not one this downgrade made.
        command.downgrade(config, "base")
        command.upgrade(config, PREVIOUS_REVISION)
        with sync_test_engine.connect() as connection:
            before = _constraint_catalog(connection)
            enum_before = _enum_catalog(connection)
            assert before is not None and enum_before is not None

        command.upgrade(config, REVISION)
        with sync_test_engine.connect() as connection:
            assert _constraint_catalog(connection) is None
            assert _enum_catalog(connection) is None

        command.downgrade(config, PREVIOUS_REVISION)
        with sync_test_engine.connect() as connection:
            after = _constraint_catalog(connection)
            enum_after = _enum_catalog(connection)
            assert after == before
            assert enum_after == enum_before
            assert connection.scalar(text('SELECT count(*) FROM public."constraint"')) == 0
    finally:
        command.upgrade(config, "head")
