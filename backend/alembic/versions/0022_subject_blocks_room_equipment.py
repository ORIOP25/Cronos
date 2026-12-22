"""Subject block rules and flags, room computers and preferred courses (W16, W22).

Existing rows keep no rule, no flag, no computer and no course, so nothing changes for them.

Revision ID: 0022_subject_blocks_room_equip
Revises: 0021_class_hour_rules
"""

import sqlalchemy as sa

from alembic import op

revision = "0022_subject_blocks_room_equip"
down_revision = "0021_class_hour_rules"
branch_labels = None
depends_on = None

SUBJECT_TABLE = "subject"
ROOM_TABLE = "room"
ROOM_COURSE_TABLE = "room_course"
BLOCK_COLUMNS = ("block_min", "block_max", "block_day_max")
FLAG_COLUMNS = (
    "is_technological",
    "block_single_shift",
    "is_concentrated",
    "requires_computers",
)
BLOCK_ORDER_CHECK = (
    "block_min <= block_max AND block_max <= block_day_max AND block_min <= block_day_max"
)

TENANT_HARDENING_SQL = """
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.{table} TO cronos_app;
GRANT SELECT, USAGE ON SEQUENCE public.{table}_id_seq TO cronos_app;
"""


def _add_subject_columns() -> None:
    for column in BLOCK_COLUMNS:
        op.add_column(SUBJECT_TABLE, sa.Column(column, sa.Integer(), nullable=True))
    for column in FLAG_COLUMNS:
        op.add_column(
            SUBJECT_TABLE,
            sa.Column(column, sa.Boolean(), server_default=sa.false(), nullable=False),
        )
    for column in BLOCK_COLUMNS:
        op.create_check_constraint(
            f"ck_subject_{column}", SUBJECT_TABLE, f"{column} BETWEEN 1 AND 12"
        )
    op.create_check_constraint("ck_subject_block_order", SUBJECT_TABLE, BLOCK_ORDER_CHECK)


def _create_room_course_table() -> None:
    op.create_table(
        ROOM_COURSE_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("room_id", sa.Integer(), nullable=False),
        sa.Column("course_id", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="room_course_pkey"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organization.id"],
            ondelete="CASCADE",
            name="fk_room_course_organization",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "room_id"],
            ["room.organization_id", "room.id"],
            ondelete="CASCADE",
            name="fk_room_course_room_org",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "course_id"],
            ["course.organization_id", "course.id"],
            ondelete="CASCADE",
            name="fk_room_course_course_org",
        ),
        sa.UniqueConstraint("organization_id", "room_id", "course_id", name="uq_room_course"),
    )
    op.create_index("ix_room_course_course", ROOM_COURSE_TABLE, ["organization_id", "course_id"])
    op.execute(f"ALTER TABLE public.{ROOM_COURSE_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{ROOM_COURSE_TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON public.{ROOM_COURSE_TABLE} TO cronos_app "
        "USING ((organization_id = app_security.current_organization_id())) "
        "WITH CHECK ((organization_id = app_security.current_organization_id()))"
    )
    op.execute(TENANT_HARDENING_SQL.format(table=ROOM_COURSE_TABLE))


def upgrade() -> None:
    _add_subject_columns()
    op.add_column(
        ROOM_TABLE,
        sa.Column("computers", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.create_check_constraint("ck_room_computers", ROOM_TABLE, "computers >= 0")
    _create_room_course_table()


def downgrade() -> None:
    op.drop_table(ROOM_COURSE_TABLE)
    op.drop_constraint("ck_room_computers", ROOM_TABLE, type_="check")
    op.drop_column(ROOM_TABLE, "computers")
    for column in (*BLOCK_COLUMNS, "block_order"):
        op.drop_constraint(f"ck_subject_{column}", SUBJECT_TABLE, type_="check")
    for column in (*BLOCK_COLUMNS, *FLAG_COLUMNS):
        op.drop_column(SUBJECT_TABLE, column)
