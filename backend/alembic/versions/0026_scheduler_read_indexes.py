"""Add the scheduler read indexes (A5).

The weekly grid reads published lessons by organization, school year, version and
date, and the occurrence readers filter logs by organization, school year, status
and withdrawal. Both composite indexes serve those tenant-scoped reads.

Revision ID: 0026_scheduler_read_indexes
Revises: 0025_drop_constraint
"""

from alembic import op

revision = "0026_scheduler_read_indexes"
down_revision = "0025_drop_constraint"
branch_labels = None
depends_on = None

LESSON_INDEX = "ix_scheduler_lesson_v1_version_date"
LOG_INDEX = "ix_scheduler_lesson_log_v1_year_status_withdrawn"


def upgrade() -> None:
    op.create_index(
        LESSON_INDEX,
        "scheduler_lesson_v1",
        ["organization_id", "school_year_id", "version_id", "school_date"],
    )
    op.create_index(
        LOG_INDEX,
        "scheduler_lesson_log_v1",
        ["organization_id", "school_year_id", "status", "withdrawn_at"],
    )


def downgrade() -> None:
    op.drop_index(LOG_INDEX, table_name="scheduler_lesson_log_v1")
    op.drop_index(LESSON_INDEX, table_name="scheduler_lesson_v1")
