"""School option to prepare timetable passes to eSchooling.

``organization_settings`` gains the opt-in switch, off by default (F6-D36).

Revision ID: 0032_eschooling_option
Revises: 0031_schedule_export
"""

import sqlalchemy as sa

from alembic import op

revision = "0032_eschooling_option"
down_revision = "0031_schedule_export"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "organization_settings",
        sa.Column(
            "eschooling_export_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    op.drop_column("organization_settings", "eschooling_export_enabled")
