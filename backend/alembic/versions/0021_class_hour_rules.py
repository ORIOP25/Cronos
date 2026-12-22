"""Class hour limits, short days, lunch turns and unplaced detail (W02, W03).

Existing schools keep no limit and no short day, so nothing changes for them.

Revision ID: 0021_class_hour_rules
Revises: 0020_school_rules
"""

import sqlalchemy as sa

from alembic import op

revision = "0021_class_hour_rules"
down_revision = "0020_school_rules"
branch_labels = None
depends_on = None

SETTINGS_TABLE = "organization_grid_settings"
TURN_TABLE = "building_lunch_turn"
UNPLACED_TABLE = "scheduler_version_unplaced_v1"
LIMIT_COLUMNS = ("class_max_day_minutes", "class_max_week_minutes")
SHORT_DAY_COLUMNS = {
    "short_day_single_minutes": 180,
    "short_day_each_minutes": 120,
    "short_day_with_group_minutes": 180,
}

TENANT_HARDENING_SQL = """
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.{table} TO cronos_app;
GRANT SELECT, USAGE ON SEQUENCE public.{table}_id_seq TO cronos_app;
"""


def _add_settings_columns() -> None:
    for column in LIMIT_COLUMNS:
        op.add_column(SETTINGS_TABLE, sa.Column(column, sa.Integer(), nullable=True))
    op.add_column(
        SETTINGS_TABLE,
        sa.Column("short_day_enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    for column, default in SHORT_DAY_COLUMNS.items():
        op.add_column(
            SETTINGS_TABLE,
            sa.Column(column, sa.Integer(), server_default=sa.text(str(default)), nullable=False),
        )
    for column in (*LIMIT_COLUMNS, *SHORT_DAY_COLUMNS):
        op.create_check_constraint(
            f"ck_organization_grid_settings_{column}", SETTINGS_TABLE, f"{column} > 0"
        )


def _create_turn_table() -> None:
    op.create_table(
        TURN_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("building_id", sa.Integer(), nullable=False),
        sa.Column("start_time", sa.Time(), nullable=False),
        sa.Column("end_time", sa.Time(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="building_lunch_turn_pkey"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organization.id"],
            ondelete="CASCADE",
            name="fk_building_lunch_turn_organization",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "building_id"],
            ["school_building.organization_id", "school_building.id"],
            ondelete="CASCADE",
            name="fk_building_lunch_turn_building_org",
        ),
        sa.UniqueConstraint(
            "organization_id", "building_id", "start_time", name="uq_building_lunch_turn_start"
        ),
        sa.CheckConstraint("start_time < end_time", name="ck_building_lunch_turn_range"),
    )
    op.execute(f"ALTER TABLE public.{TURN_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{TURN_TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON public.{TURN_TABLE} TO cronos_app "
        "USING ((organization_id = app_security.current_organization_id())) "
        "WITH CHECK ((organization_id = app_security.current_organization_id()))"
    )
    op.execute(TENANT_HARDENING_SQL.format(table=TURN_TABLE))


def upgrade() -> None:
    _add_settings_columns()
    _create_turn_table()
    op.add_column(UNPLACED_TABLE, sa.Column("cause_detail", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column(UNPLACED_TABLE, "cause_detail")
    op.drop_table(TURN_TABLE)
    for column in (*LIMIT_COLUMNS, *SHORT_DAY_COLUMNS):
        op.drop_constraint(f"ck_organization_grid_settings_{column}", SETTINGS_TABLE, type_="check")
    for column in (*LIMIT_COLUMNS, "short_day_enabled", *SHORT_DAY_COLUMNS):
        op.drop_column(SETTINGS_TABLE, column)
