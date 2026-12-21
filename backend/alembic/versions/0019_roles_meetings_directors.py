"""Roles, meetings, directors and DSD role columns (W21, W24, W26).

Creates ``school_role_type``, ``teacher_role``, ``teacher_role_slot``,
``school_meeting`` and ``school_meeting_teacher`` with forced RLS and composite
tenant foreign keys. Every existing school receives the four default role
types (Direção de turma, Direção de curso, Direção and Outros). Adds
``organization_grid_settings.role_weeks_per_year`` (40) and
``role_margin_percent`` (50), and nullable ``director_teacher_id`` on ``class``
and ``course`` with column-specific ``ON DELETE SET NULL`` so deleting a
teacher preserves the class and course (F3-R32).

Revision ID: 0019_roles_meetings_directors
Revises: 0018_school_buildings
"""

import sqlalchemy as sa

from alembic import op

revision = "0019_roles_meetings_directors"
down_revision = "0018_school_buildings"
branch_labels = None
depends_on = None

ROLE_TYPE_TABLE = "school_role_type"
TEACHER_ROLE_TABLE = "teacher_role"
TEACHER_ROLE_SLOT_TABLE = "teacher_role_slot"
MEETING_TABLE = "school_meeting"
MEETING_TEACHER_TABLE = "school_meeting_teacher"
ROLE_TABLES = (
    ROLE_TYPE_TABLE,
    TEACHER_ROLE_TABLE,
    TEACHER_ROLE_SLOT_TABLE,
    MEETING_TABLE,
    MEETING_TEACHER_TABLE,
)
DIRECTOR_TABLES = (
    ("class", "fk_class_director_teacher_org"),
    ("course", "fk_course_director_teacher_org"),
)
ROLE_WEEKS_CHECK = "ck_organization_grid_settings_role_weeks_per_year"
ROLE_MARGIN_CHECK = "ck_organization_grid_settings_role_margin_percent"

TENANT_HARDENING_SQL = """
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.{table} TO cronos_app;
GRANT SELECT, USAGE ON SEQUENCE public.{table}_id_seq TO cronos_app;
"""


def _enable_tenant_rls_and_grants(table: str) -> None:
    op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON public.{table} TO cronos_app "
        "USING ((organization_id = app_security.current_organization_id())) "
        "WITH CHECK ((organization_id = app_security.current_organization_id()))"
    )
    op.execute(TENANT_HARDENING_SQL.format(table=table))


def _create_role_type_table() -> None:
    op.create_table(
        ROLE_TYPE_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("code", sa.String(length=50), nullable=False),
        sa.Column("is_system", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("is_archived", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="school_role_type_pkey"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organization.id"],
            ondelete="CASCADE",
            name="fk_school_role_type_organization",
        ),
        sa.UniqueConstraint("organization_id", "id", name="uq_school_role_type_org_id"),
        sa.UniqueConstraint("organization_id", "name", name="uq_school_role_type_org_name"),
        sa.UniqueConstraint("organization_id", "code", name="uq_school_role_type_org_code"),
    )
    _enable_tenant_rls_and_grants(ROLE_TYPE_TABLE)


def _seed_default_role_types() -> None:
    op.execute(
        f"""
        INSERT INTO public.{ROLE_TYPE_TABLE}
            (organization_id, name, code, is_system, sort_order, is_archived)
        SELECT school.id, defaults.name, defaults.code, true, defaults.sort_order, false
        FROM public.organization AS school
        CROSS JOIN (
            VALUES
                ('Direção de turma', 'DT', 0),
                ('Direção de curso', 'DC', 1),
                ('Direção', 'DIRECAO', 2),
                ('Outros', 'OUTROS', 3)
        ) AS defaults(name, code, sort_order)
        ON CONFLICT DO NOTHING
        """
    )


def _create_teacher_role_table() -> None:
    op.create_table(
        TEACHER_ROLE_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("teacher_id", sa.Integer(), nullable=False),
        sa.Column("role_type_id", sa.Integer(), nullable=False),
        sa.Column("annual_minutes", sa.Integer(), nullable=False),
        sa.Column("protected", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("class_id", sa.Integer(), nullable=True),
        sa.Column("course_id", sa.Integer(), nullable=True),
        sa.Column(
            "source", sa.String(length=20), server_default=sa.text("'manual'"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="teacher_role_pkey"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organization.id"],
            ondelete="CASCADE",
            name="fk_teacher_role_organization",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "teacher_id"],
            ["teacher.organization_id", "teacher.id"],
            ondelete="CASCADE",
            name="fk_teacher_role_teacher_org",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "role_type_id"],
            ["school_role_type.organization_id", "school_role_type.id"],
            name="fk_teacher_role_role_type_org",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "class_id"],
            ["class.organization_id", "class.id"],
            ondelete="SET NULL (class_id)",
            name="fk_teacher_role_class_org",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "course_id"],
            ["course.organization_id", "course.id"],
            ondelete="SET NULL (course_id)",
            name="fk_teacher_role_course_org",
        ),
        sa.UniqueConstraint("organization_id", "id", name="uq_teacher_role_org_id"),
        sa.CheckConstraint("annual_minutes > 0", name="ck_teacher_role_annual_minutes"),
        sa.CheckConstraint("source IN ('manual', 'dsd_import')", name="ck_teacher_role_source"),
    )
    _enable_tenant_rls_and_grants(TEACHER_ROLE_TABLE)


def _create_teacher_role_slot_table() -> None:
    op.create_table(
        TEACHER_ROLE_SLOT_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("teacher_role_id", sa.Integer(), nullable=False),
        sa.Column("timeslot_id", sa.Integer(), nullable=False),
        sa.Column("week", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="teacher_role_slot_pkey"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organization.id"],
            ondelete="CASCADE",
            name="fk_teacher_role_slot_organization",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "teacher_role_id"],
            ["teacher_role.organization_id", "teacher_role.id"],
            ondelete="CASCADE",
            name="fk_teacher_role_slot_teacher_role_org",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "timeslot_id"],
            ["timeslot.organization_id", "timeslot.id"],
            ondelete="CASCADE",
            name="fk_teacher_role_slot_timeslot_org",
        ),
        sa.UniqueConstraint(
            "organization_id",
            "teacher_role_id",
            "timeslot_id",
            "week",
            name="uq_teacher_role_slot_slot",
        ),
        sa.CheckConstraint("week IN (1, 2)", name="ck_teacher_role_slot_week"),
    )
    _enable_tenant_rls_and_grants(TEACHER_ROLE_SLOT_TABLE)


def _add_role_settings_columns() -> None:
    op.add_column(
        "organization_grid_settings",
        sa.Column(
            "role_weeks_per_year", sa.Integer(), server_default=sa.text("40"), nullable=False
        ),
    )
    op.add_column(
        "organization_grid_settings",
        sa.Column(
            "role_margin_percent", sa.Integer(), server_default=sa.text("50"), nullable=False
        ),
    )
    op.create_check_constraint(
        ROLE_WEEKS_CHECK, "organization_grid_settings", "role_weeks_per_year > 0"
    )
    op.create_check_constraint(
        ROLE_MARGIN_CHECK,
        "organization_grid_settings",
        "role_margin_percent >= 0 AND role_margin_percent <= 100",
    )


def _add_director_columns() -> None:
    for table, constraint in DIRECTOR_TABLES:
        op.add_column(table, sa.Column("director_teacher_id", sa.Integer(), nullable=True))
        op.create_foreign_key(
            constraint,
            table,
            "teacher",
            ["organization_id", "director_teacher_id"],
            ["organization_id", "id"],
            ondelete="SET NULL (director_teacher_id)",
        )


def _create_meeting_tables() -> None:
    op.create_table(
        MEETING_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=150), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("start_time", sa.Time(), nullable=False),
        sa.Column("end_time", sa.Time(), nullable=False),
        sa.Column("building_id", sa.Integer(), nullable=True),
        sa.Column("role_type_id", sa.Integer(), nullable=True),
        sa.Column("participant_mode", sa.String(length=20), nullable=False),
        sa.PrimaryKeyConstraint("id", name="school_meeting_pkey"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organization.id"],
            ondelete="CASCADE",
            name="fk_school_meeting_organization",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "building_id"],
            ["school_building.organization_id", "school_building.id"],
            ondelete="SET NULL (building_id)",
            name="fk_school_meeting_building_org",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "role_type_id"],
            ["school_role_type.organization_id", "school_role_type.id"],
            ondelete="SET NULL (role_type_id)",
            name="fk_school_meeting_role_type_org",
        ),
        sa.UniqueConstraint("organization_id", "id", name="uq_school_meeting_org_id"),
        sa.CheckConstraint("start_time < end_time", name="ck_school_meeting_time_range"),
        sa.CheckConstraint(
            "participant_mode IN ('ALL', 'LISTED', 'ALL_EXCEPT')",
            name="ck_school_meeting_participant_mode",
        ),
    )
    _enable_tenant_rls_and_grants(MEETING_TABLE)

    op.create_table(
        MEETING_TEACHER_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("meeting_id", sa.Integer(), nullable=False),
        sa.Column("teacher_id", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="school_meeting_teacher_pkey"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organization.id"],
            ondelete="CASCADE",
            name="fk_school_meeting_teacher_organization",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "meeting_id"],
            ["school_meeting.organization_id", "school_meeting.id"],
            ondelete="CASCADE",
            name="fk_school_meeting_teacher_meeting_org",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "teacher_id"],
            ["teacher.organization_id", "teacher.id"],
            ondelete="CASCADE",
            name="fk_school_meeting_teacher_teacher_org",
        ),
        sa.UniqueConstraint(
            "organization_id",
            "meeting_id",
            "teacher_id",
            name="uq_school_meeting_teacher_attendee",
        ),
    )
    _enable_tenant_rls_and_grants(MEETING_TEACHER_TABLE)


def upgrade() -> None:
    _create_role_type_table()
    _seed_default_role_types()
    _create_teacher_role_table()
    _create_teacher_role_slot_table()
    _add_role_settings_columns()
    _add_director_columns()
    _create_meeting_tables()


def downgrade() -> None:
    op.drop_table(MEETING_TEACHER_TABLE)
    op.drop_table(MEETING_TABLE)
    for table, constraint in DIRECTOR_TABLES:
        op.drop_constraint(constraint, table, type_="foreignkey")
        op.drop_column(table, "director_teacher_id")
    op.drop_constraint(ROLE_MARGIN_CHECK, "organization_grid_settings", type_="check")
    op.drop_constraint(ROLE_WEEKS_CHECK, "organization_grid_settings", type_="check")
    op.drop_column("organization_grid_settings", "role_margin_percent")
    op.drop_column("organization_grid_settings", "role_weeks_per_year")
    op.drop_table(TEACHER_ROLE_SLOT_TABLE)
    op.drop_table(TEACHER_ROLE_TABLE)
    op.drop_table(ROLE_TYPE_TABLE)
