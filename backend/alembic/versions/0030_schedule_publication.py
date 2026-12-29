"""Publish schedules by periods: the school option and the last published day.

``organization_settings`` gains the opt-in switch, off by default. The active
school-year state stores one date, ``published_until``: everything up to that
day is visible. There is no periods table; the history is kept in
``scheduler_state_version_events`` with ``entity_type='SCHEDULE_PUBLICATION'``.

Revision ID: 0030_schedule_publication
Revises: 0029_bootstrap_display_name
"""

import sqlalchemy as sa

from alembic import op

revision = "0030_schedule_publication"
down_revision = "0029_bootstrap_display_name"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "organization_settings",
        sa.Column(
            "publish_by_periods_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "scheduler_school_year_state",
        sa.Column("published_until", sa.Date(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("scheduler_school_year_state", "published_until")
    op.drop_column("organization_settings", "publish_by_periods_enabled")
