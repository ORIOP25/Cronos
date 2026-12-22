"""School rules with dates (W01, W26).

Creates ``school_rule`` and ``school_rule_target`` with forced RLS and composite
tenant foreign keys. A target names exactly one resource and is deleted with it;
``school_rule.target_count`` keeps how many there were, so a rule that lost one
is shown to confirm and never widens (F4-R47).

Revision ID: 0020_school_rules
Revises: 0019_roles_meetings_directors
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0020_school_rules"
down_revision = "0019_roles_meetings_directors"
branch_labels = None
depends_on = None

RULE_TABLE = "school_rule"
TARGET_TABLE = "school_rule_target"
TARGET_TABLES = {
    "teacher": "teacher",
    "class": "class",
    "subject": "subject",
    "module": "module",
    "course": "course",
    "room": "room",
    "building": "school_building",
}
TARGET_COLUMNS = tuple(f"{kind}_id" for kind in TARGET_TABLES)
RULE_KINDS = (
    "UNAVAILABLE",
    "SWAP_DAY",
    "NO_LESSONS",
    "SUBJECT_WINDOW",
    "ROLE_MARGIN",
    "TEACHER_HOURS",
    "TEACHER_DAYS",
    "MAX_SIMULTANEOUS",
    "BLOCK_EXCEPTION",
    "BALANCE_CLASSES",
    "PRIORITY_CLASSES",
    "ROOM_REQUIRED",
    "ROOM_PREFERRED",
    "ROOM_RESERVED",
    "ROOM_FORBIDDEN",
    "ROOM_EXCEPTION",
    "FIXED_LESSON",
)

TENANT_HARDENING_SQL = """
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.{table} TO cronos_app;
GRANT SELECT, USAGE ON SEQUENCE public.{table}_id_seq TO cronos_app;
"""


def _enable_tenant_rls_and_grants(table: str) -> None:
    op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON public.{table} TO cronos_app "
        "USING ((organization_id = app_security.current_organization_id())) "
        "WITH CHECK ((organization_id = app_security.current_organization_id()))"
    )
    op.execute(TENANT_HARDENING_SQL.format(table=table))


def _create_rule_table() -> None:
    op.create_table(
        RULE_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=30), nullable=False),
        sa.Column("strength", sa.String(length=20), nullable=False),
        sa.Column(
            "status", sa.String(length=20), server_default=sa.text("'ACTIVE'"), nullable=False
        ),
        sa.Column("starts_on", sa.Date(), nullable=True),
        sa.Column("ends_on", sa.Date(), nullable=True),
        sa.Column("weekdays", postgresql.ARRAY(sa.SmallInteger()), nullable=True),
        sa.Column("dates", postgresql.ARRAY(sa.Date()), nullable=True),
        sa.Column("repeat_weeks", sa.SmallInteger(), server_default=sa.text("1"), nullable=False),
        sa.Column("repeat_anchor", sa.Date(), nullable=True),
        sa.Column("start_time", sa.Time(), nullable=True),
        sa.Column("end_time", sa.Time(), nullable=True),
        sa.Column(
            "params",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("target_count", sa.Integer(), nullable=False),
        sa.Column("created_by_membership_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="school_rule_pkey"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organization.id"],
            ondelete="CASCADE",
            name="fk_school_rule_organization",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "created_by_membership_id"],
            ["organization_membership.organization_id", "organization_membership.id"],
            ondelete="SET NULL (created_by_membership_id)",
            name="fk_school_rule_created_by_membership_id_org",
        ),
        sa.UniqueConstraint("organization_id", "id", name="uq_school_rule_org_id"),
        sa.CheckConstraint(
            f"kind IN ({', '.join(repr(kind) for kind in RULE_KINDS)})",
            name="ck_school_rule_kind",
        ),
        sa.CheckConstraint("strength IN ('HARD', 'PREFERENCE')", name="ck_school_rule_strength"),
        sa.CheckConstraint(
            "status IN ('ACTIVE', 'OFF', 'TO_CONFIRM')", name="ck_school_rule_status"
        ),
        sa.CheckConstraint("ends_on >= starts_on", name="ck_school_rule_date_range"),
        sa.CheckConstraint(
            "(start_time IS NULL) = (end_time IS NULL) AND start_time < end_time",
            name="ck_school_rule_time_range",
        ),
        sa.CheckConstraint(
            "repeat_weeks IN (1, 2) AND (repeat_weeks = 1 OR repeat_anchor IS NOT NULL)",
            name="ck_school_rule_repeat",
        ),
        sa.CheckConstraint("target_count >= 0", name="ck_school_rule_target_count"),
    )
    _enable_tenant_rls_and_grants(RULE_TABLE)


def _create_target_table() -> None:
    op.create_table(
        TARGET_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("rule_id", sa.Integer(), nullable=False),
        sa.Column(
            "role", sa.String(length=10), server_default=sa.text("'INCLUDE'"), nullable=False
        ),
        *(sa.Column(column, sa.Integer(), nullable=True) for column in TARGET_COLUMNS),
        sa.PrimaryKeyConstraint("id", name="school_rule_target_pkey"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organization.id"],
            ondelete="CASCADE",
            name="fk_school_rule_target_organization",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "rule_id"],
            ["school_rule.organization_id", "school_rule.id"],
            ondelete="CASCADE",
            name="fk_school_rule_target_rule_org",
        ),
        *(
            sa.ForeignKeyConstraint(
                ["organization_id", f"{kind}_id"],
                [f"{table}.organization_id", f"{table}.id"],
                ondelete="CASCADE",
                name=f"fk_school_rule_target_{kind}_org",
            )
            for kind, table in TARGET_TABLES.items()
        ),
        sa.UniqueConstraint(
            "organization_id",
            "rule_id",
            *TARGET_COLUMNS,
            name="uq_school_rule_target_target",
            postgresql_nulls_not_distinct=True,
        ),
        sa.CheckConstraint(
            f"num_nonnulls({', '.join(TARGET_COLUMNS)}) = 1", name="ck_school_rule_target_one"
        ),
        sa.CheckConstraint("role IN ('INCLUDE', 'EXCEPT')", name="ck_school_rule_target_role"),
    )
    for kind, column in zip(TARGET_TABLES, TARGET_COLUMNS, strict=True):
        op.create_index(
            f"ix_school_rule_target_{kind}",
            TARGET_TABLE,
            ["organization_id", column],
            postgresql_where=sa.text(f"{column} IS NOT NULL"),
        )
    _enable_tenant_rls_and_grants(TARGET_TABLE)


def upgrade() -> None:
    _create_rule_table()
    _create_target_table()


def downgrade() -> None:
    op.drop_table(TARGET_TABLE)
    op.drop_table(RULE_TABLE)
