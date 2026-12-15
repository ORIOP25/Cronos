"""Teachers without an account, process numbers and the two lesson switches.

``teacher.process_number`` is text (leading zeros survive), optional and unique per
school. ``organization_membership.account_id`` accepts NULL, but only for a
``scheduler_only`` member. ``organization_settings`` gains the lesson-log and
lesson-approval switches; logs off forces approval off. The SQL functions from 0001
join on ``account_id``, so a NULL account never matches them. Table-level grants to
``cronos_app`` already cover the new columns, and no definer function reads them.

Revision ID: 0012_teacher_process_switches
Revises: 0011_reservation_release
"""

import sqlalchemy as sa

from alembic import op

revision = "0012_teacher_process_switches"
down_revision = "0011_reservation_release"
branch_labels = None
depends_on = None

PROCESS_NUMBER_UNIQUE = "uq_teacher_org_process_number"
PROCESS_NUMBER_CHECK = "ck_teacher_process_number_not_blank"
ACCOUNT_REQUIRED_CHECK = "ck_membership_account_required"
SWITCHES_CHECK = "ck_org_settings_logs_off_approval_off"


def upgrade() -> None:
    op.add_column("teacher", sa.Column("process_number", sa.String(length=40), nullable=True))
    op.create_unique_constraint(
        PROCESS_NUMBER_UNIQUE, "teacher", ["organization_id", "process_number"]
    )
    op.create_check_constraint(
        PROCESS_NUMBER_CHECK, "teacher", "process_number IS NULL OR btrim(process_number) <> ''"
    )

    op.alter_column("organization_membership", "account_id", nullable=True)
    op.create_check_constraint(
        ACCOUNT_REQUIRED_CHECK,
        "organization_membership",
        "account_id IS NOT NULL OR teacher_access_mode IS NOT DISTINCT FROM 'scheduler_only'",
    )

    for column in ("lesson_logs_enabled", "lesson_approval_enabled"):
        op.add_column(
            "organization_settings",
            sa.Column(column, sa.Boolean(), nullable=False, server_default=sa.text("true")),
        )
    op.create_check_constraint(
        SWITCHES_CHECK,
        "organization_settings",
        "lesson_logs_enabled OR NOT lesson_approval_enabled",
    )


def downgrade() -> None:
    orphans = (
        op.get_bind()
        .execute(sa.text("SELECT count(*) FROM organization_membership WHERE account_id IS NULL"))
        .scalar_one()
    )
    if orphans:
        raise RuntimeError(
            f"Cannot downgrade: {orphans} member(s) have no account. "
            "Give them an account or remove them first; nothing is changed automatically."
        )

    op.drop_constraint(SWITCHES_CHECK, "organization_settings", type_="check")
    op.drop_column("organization_settings", "lesson_approval_enabled")
    op.drop_column("organization_settings", "lesson_logs_enabled")

    op.drop_constraint(ACCOUNT_REQUIRED_CHECK, "organization_membership", type_="check")
    op.alter_column("organization_membership", "account_id", nullable=False)

    op.drop_constraint(PROCESS_NUMBER_CHECK, "teacher", type_="check")
    op.drop_constraint(PROCESS_NUMBER_UNIQUE, "teacher", type_="unique")
    op.drop_column("teacher", "process_number")
