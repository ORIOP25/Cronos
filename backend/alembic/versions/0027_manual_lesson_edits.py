"""Let the app move and remove a published lesson (F5-W05).

The app could only read and insert published lessons. An edit by hand changes the
date, the hours and the room of a lesson, or deletes it with its slices. The teacher,
the class and the credit of a published lesson stay immutable.

A lesson of a pending proposal may point to the lesson that is removed: the pointer
becomes empty, and the proposal is already stale by then.

Revision ID: 0027_manual_lesson_edits
Revises: 0026_scheduler_read_indexes
"""

from alembic import op

revision = "0027_manual_lesson_edits"
down_revision = "0026_scheduler_read_indexes"
branch_labels = None
depends_on = None

LESSON = "public.scheduler_lesson_v1"
SLICE = "public.scheduler_lesson_slice_v1"
SOURCE_FK = "fk_scheduler_lesson_v1_source"
SOURCE_COLUMNS = ["organization_id", "school_year_id", "source_lesson_id"]
TARGET_COLUMNS = ["organization_id", "school_year_id", "id"]


def _source_foreign_key(ondelete: str | None) -> None:
    op.drop_constraint(SOURCE_FK, "scheduler_lesson_v1", type_="foreignkey")
    op.create_foreign_key(
        SOURCE_FK,
        "scheduler_lesson_v1",
        "scheduler_lesson_v1",
        SOURCE_COLUMNS,
        TARGET_COLUMNS,
        ondelete=ondelete,
    )


def upgrade() -> None:
    op.execute(
        f"GRANT UPDATE (school_date, starts_at, ends_at, room_id) ON TABLE {LESSON} TO cronos_app"
    )
    op.execute(f"GRANT DELETE ON TABLE {LESSON} TO cronos_app")
    op.execute(f"GRANT DELETE ON TABLE {SLICE} TO cronos_app")
    _source_foreign_key("SET NULL (source_lesson_id)")
    # Removing a lesson looks for the lessons that point to it.
    op.create_index(
        "ix_scheduler_lesson_v1_source",
        "scheduler_lesson_v1",
        ["source_lesson_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_scheduler_lesson_v1_source", table_name="scheduler_lesson_v1")
    _source_foreign_key(None)
    op.execute(f"REVOKE DELETE ON TABLE {SLICE} FROM cronos_app")
    op.execute(f"REVOKE DELETE ON TABLE {LESSON} FROM cronos_app")
    op.execute(
        f"REVOKE UPDATE (school_date, starts_at, ends_at, room_id) ON TABLE {LESSON}"
        " FROM cronos_app"
    )
