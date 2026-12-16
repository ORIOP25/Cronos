"""External codes, the school import record and a required lesson teacher.

``class``, ``room``, ``subject`` and ``class_subject_link`` gain an optional
``external_code`` (the code of the school's other system). A class or room code is
unique among the school's live rows. ``school_import`` records each workbook that was
loaded. ``scheduler_lesson_v1.teacher_id`` is filled again from the assignment for
lessons that old code wrote during the deploy, then refuses NULL.

Revision ID: 0014_school_import
Revises: 0013_class_module_values
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0014_school_import"
down_revision = "0013_class_module_values"
branch_labels = None
depends_on = None

CODE_TABLES = ("class", "room", "subject", "class_subject_link")
UNIQUE_TABLES = ("class", "room")
IMPORT_TABLE = "school_import"


def _check(table: str) -> str:
    return f"ck_{table}_external_code_not_blank"


def upgrade() -> None:
    for table in CODE_TABLES:
        op.add_column(table, sa.Column("external_code", sa.String(length=50), nullable=True))
        op.create_check_constraint(
            _check(table), table, "external_code IS NULL OR btrim(external_code) <> ''"
        )
    for table in UNIQUE_TABLES:
        op.create_index(
            f"uq_{table}_external_code",
            table,
            ["organization_id", "external_code"],
            unique=True,
            postgresql_where=sa.text("external_code IS NOT NULL AND NOT is_archived"),
        )

    op.create_table(
        IMPORT_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=30), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("totals", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("school_year_start_year", sa.Integer(), nullable=False),
        sa.Column("created_by_membership_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organization.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["created_by_membership_id"], ["organization_membership.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name="school_import_pkey"),
    )
    op.create_index("ix_school_import_organization_id", IMPORT_TABLE, ["organization_id"])
    op.execute(f"ALTER TABLE public.{IMPORT_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{IMPORT_TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON public.{IMPORT_TABLE} TO cronos_app "
        "USING ((organization_id = app_security.current_organization_id())) "
        "WITH CHECK ((organization_id = app_security.current_organization_id()))"
    )
    op.execute(f"GRANT SELECT,INSERT ON TABLE public.{IMPORT_TABLE} TO cronos_app")
    op.execute(f"GRANT SELECT,USAGE ON SEQUENCE public.{IMPORT_TABLE}_id_seq TO cronos_app")

    # Runs as cronos_migrator, which bypasses the forced row-level security.
    op.execute(
        "UPDATE public.scheduler_lesson_v1 l SET teacher_id = a.teacher_id "
        "FROM public.curricular_assignment a "
        "WHERE l.teacher_id IS NULL AND a.organization_id = l.organization_id "
        "AND a.id = l.assignment_id"
    )
    op.alter_column("scheduler_lesson_v1", "teacher_id", nullable=False)


def downgrade() -> None:
    op.alter_column("scheduler_lesson_v1", "teacher_id", nullable=True)
    op.drop_table(IMPORT_TABLE)
    for table in UNIQUE_TABLES:
        op.drop_index(f"uq_{table}_external_code", table_name=table)
    for table in CODE_TABLES:
        op.drop_constraint(_check(table), table, type_="check")
        op.drop_column(table, "external_code")
