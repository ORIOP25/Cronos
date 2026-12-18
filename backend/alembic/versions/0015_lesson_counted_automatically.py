"""Mark lessons that the timetable counted instead of a teacher.

``scheduler_lesson_log_v1`` and ``lesson_log`` gain ``counted_automatically``
(``NOT NULL``, ``false`` for every existing row). Table-level grants to
``cronos_app`` already cover the new column, and no definer function reads it.

Revision ID: 0015_counted_automatically
Revises: 0014_school_import
"""

import sqlalchemy as sa

from alembic import op

revision = "0015_counted_automatically"
down_revision = "0014_school_import"
branch_labels = None
depends_on = None

TABLES = ("scheduler_lesson_log_v1", "lesson_log")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(
            table,
            sa.Column(
                "counted_automatically",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("false"),
            ),
        )


def downgrade() -> None:
    for table in TABLES:
        op.drop_column(table, "counted_automatically")
