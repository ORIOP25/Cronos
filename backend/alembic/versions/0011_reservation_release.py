"""Let the app release recovery reservations once their debt is settled.

Recording a lesson or annulling a retired module's debt shrinks or deletes the
reservations that exceed the open debt (``release_excess_reservations``). The
baseline granted ``cronos_app`` only ``SELECT, INSERT`` on the table, so that
release failed with a privilege error under the runtime role.

Revision ID: 0011_reservation_release
Revises: 0010_public_class_timetable
"""

from alembic import op

revision = "0011_reservation_release"
down_revision = "0010_public_class_timetable"
branch_labels = None
depends_on = None

TABLE = "public.scheduler_recovery_reservation_v1"


def upgrade() -> None:
    op.execute(f"GRANT UPDATE,DELETE ON TABLE {TABLE} TO cronos_app")


def downgrade() -> None:
    op.execute(f"REVOKE UPDATE,DELETE ON TABLE {TABLE} FROM cronos_app")
