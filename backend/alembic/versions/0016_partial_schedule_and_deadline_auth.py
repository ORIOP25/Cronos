"""Partial schedule unplaced demand and class deadline authorizations.

Adds ``scheduler_version_unplaced_v1`` (W09) to persist unplaced curricular
demand per candidate or active schedule version, and
``scheduler_class_deadline_authorization`` (W10) to persist per-class
authorizations to schedule past ``preferred_end_date`` up to ``hard_end_date``.

Revision ID: 0016_partial_and_deadline_auth
Revises: 0015_counted_automatically
"""

import sqlalchemy as sa

from alembic import op

revision = "0016_partial_and_deadline_auth"
down_revision = "0015_counted_automatically"
branch_labels = None
depends_on = None

UNPLACED_TABLE = "scheduler_version_unplaced_v1"
UNPLACED_INDEX = "ix_scheduler_version_unplaced_v1_org_version"
DEADLINE_AUTH_TABLE = "scheduler_class_deadline_authorization"


def _enable_tenant_rls_and_grants(table: str) -> None:
    op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON public.{table} TO cronos_app "
        "USING ((organization_id = app_security.current_organization_id())) "
        "WITH CHECK ((organization_id = app_security.current_organization_id()))"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.{table} TO cronos_app")
    op.execute(f"GRANT SELECT, USAGE ON SEQUENCE public.{table}_id_seq TO cronos_app")


def upgrade() -> None:
    op.create_table(
        UNPLACED_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("school_year_id", sa.Integer(), nullable=False),
        sa.Column("version_id", sa.Integer(), nullable=False),
        sa.Column("assignment_id", sa.Integer(), nullable=False),
        sa.Column("teaching_unit_key", sa.String(length=160), nullable=False),
        sa.Column("module_id", sa.Integer(), nullable=False),
        sa.Column("unplaced_minutes", sa.Integer(), nullable=False),
        sa.Column("cause_code", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="scheduler_version_unplaced_v1_pkey"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organization.id"],
            ondelete="CASCADE",
            name="scheduler_version_unplaced_v1_organization_id_fkey",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "school_year_id", "version_id"],
            [
                "scheduler_version_v1.organization_id",
                "scheduler_version_v1.school_year_id",
                "scheduler_version_v1.id",
            ],
            ondelete="CASCADE",
            name="fk_scheduler_version_unplaced_v1_version",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "school_year_id", "assignment_id"],
            [
                "curricular_assignment.organization_id",
                "curricular_assignment.school_year_id",
                "curricular_assignment.id",
            ],
            ondelete="RESTRICT",
            name="fk_scheduler_version_unplaced_v1_assignment",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "module_id"],
            ["module.organization_id", "module.id"],
            ondelete="RESTRICT",
            name="fk_scheduler_version_unplaced_v1_module",
        ),
        sa.UniqueConstraint(
            "organization_id",
            "version_id",
            "assignment_id",
            "module_id",
            name="uq_scheduler_version_unplaced_v1_item",
        ),
        sa.CheckConstraint(
            "unplaced_minutes > 0",
            name="ck_scheduler_version_unplaced_v1_minutes",
        ),
    )
    op.create_index(UNPLACED_INDEX, UNPLACED_TABLE, ["organization_id", "version_id"])
    _enable_tenant_rls_and_grants(UNPLACED_TABLE)

    op.create_table(
        DEADLINE_AUTH_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("school_year_id", sa.Integer(), nullable=False),
        sa.Column("class_id", sa.Integer(), nullable=False),
        sa.Column("authorized_by_membership_id", sa.Integer(), nullable=True),
        sa.Column(
            "authorized_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="scheduler_class_deadline_authorization_pkey"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organization.id"],
            ondelete="CASCADE",
            name="scheduler_class_deadline_authorization_organization_id_fkey",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "school_year_id"],
            ["scheduler_school_year.organization_id", "scheduler_school_year.id"],
            ondelete="CASCADE",
            name="fk_scheduler_class_deadline_auth_year_org",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "class_id"],
            ["class.organization_id", "class.id"],
            ondelete="CASCADE",
            name="fk_scheduler_class_deadline_auth_class_org",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "authorized_by_membership_id"],
            ["organization_membership.organization_id", "organization_membership.id"],
            ondelete="SET NULL",
            name="fk_scheduler_class_deadline_auth_membership_org",
        ),
        sa.UniqueConstraint(
            "organization_id",
            "school_year_id",
            "class_id",
            name="uq_scheduler_class_deadline_auth_year_class",
        ),
    )
    _enable_tenant_rls_and_grants(DEADLINE_AUTH_TABLE)


def downgrade() -> None:
    op.drop_table(DEADLINE_AUTH_TABLE)
    op.drop_index(UNPLACED_INDEX, table_name=UNPLACED_TABLE)
    op.drop_table(UNPLACED_TABLE)
