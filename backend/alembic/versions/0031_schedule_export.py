"""Schedule export record: who exported what, when and with which revision.

``schedule_export`` keeps one row per generated PDF or ZIP bundle. The file itself
is never stored; ``sha256`` identifies its exact bytes and ``revision_number`` is a
readable per-year number that only grows when the active version or the school's
input revision changed since the last export.

Revision ID: 0031_schedule_export
Revises: 0030_schedule_publication
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0031_schedule_export"
down_revision = "0030_schedule_publication"
branch_labels = None
depends_on = None

EXPORT_TABLE = "schedule_export"
EXPORT_KINDS = ("PDF_CLASSES", "PDF_TEACHERS", "PDF_ZIP", "ESCHOOLING")


def upgrade() -> None:
    op.create_table(
        EXPORT_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("school_year_id", sa.Integer(), nullable=False),
        sa.Column("export_kind", sa.String(length=32), nullable=False),
        sa.Column("date_from", sa.Date(), nullable=False),
        sa.Column("date_to", sa.Date(), nullable=False),
        sa.Column("version_id", sa.Integer(), nullable=True),
        sa.Column("input_revision", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("file_size_bytes", sa.Integer(), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_by_membership_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="schedule_export_pkey"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organization.id"],
            ondelete="CASCADE",
            name="fk_schedule_export_organization",
        ),
        sa.ForeignKeyConstraint(
            ["school_year_id"],
            ["scheduler_school_year.id"],
            ondelete="CASCADE",
            name="fk_schedule_export_school_year",
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["scheduler_version_v1.id"],
            ondelete="SET NULL",
            name="fk_schedule_export_version",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "created_by_membership_id"],
            ["organization_membership.organization_id", "organization_membership.id"],
            ondelete="SET NULL (created_by_membership_id)",
            name="fk_schedule_export_created_by_membership_id_org",
        ),
        sa.CheckConstraint(
            f"export_kind IN ({', '.join(repr(kind) for kind in EXPORT_KINDS)})",
            name="ck_schedule_export_export_kind",
        ),
    )
    op.create_index(
        "ix_schedule_export_org_year_created",
        EXPORT_TABLE,
        ["organization_id", "school_year_id", "created_at", "id"],
    )
    op.execute(f"ALTER TABLE public.{EXPORT_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{EXPORT_TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON public.{EXPORT_TABLE} TO cronos_app "
        "USING ((organization_id = app_security.current_organization_id())) "
        "WITH CHECK ((organization_id = app_security.current_organization_id()))"
    )
    op.execute(f"GRANT SELECT, INSERT ON TABLE public.{EXPORT_TABLE} TO cronos_app")
    op.execute(f"GRANT SELECT, USAGE ON SEQUENCE public.{EXPORT_TABLE}_id_seq TO cronos_app")


def downgrade() -> None:
    op.drop_table(EXPORT_TABLE)
