"""Student groups and their published lessons (S18).

A group joins some students of several classes with one teacher, one room and
weekly minutes; only the number of students per class is stored. Teacher, room
and subject cannot be deleted while a group uses them. Deleting a class removes
its row and ``student_group.class_count`` keeps how many there were.
``scheduler_group_lesson_v1`` is append-only, like ``scheduler_lesson_v1``.

Revision ID: 0023_student_groups
Revises: 0022_subject_blocks_room_equip
"""

import sqlalchemy as sa

from alembic import op

revision = "0023_student_groups"
down_revision = "0022_subject_blocks_room_equip"
branch_labels = None
depends_on = None

GROUP_TABLE = "student_group"
MEMBER_TABLE = "student_group_class"
LESSON_TABLE = "scheduler_group_lesson_v1"


def _enable_tenant_rls_and_grants(table: str, privileges: str) -> None:
    op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON public.{table} TO cronos_app "
        "USING ((organization_id = app_security.current_organization_id())) "
        "WITH CHECK ((organization_id = app_security.current_organization_id()))"
    )
    op.execute(f"GRANT {privileges} ON TABLE public.{table} TO cronos_app")
    op.execute(f"GRANT SELECT, USAGE ON SEQUENCE public.{table}_id_seq TO cronos_app")


def _organization_fk(table: str, ondelete: str | None = "CASCADE") -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["organization_id"],
        ["organization.id"],
        ondelete=ondelete,
        name=f"fk_{table}_organization",
    )


def _tenant_fk(
    name: str, column: str, target: str, ondelete: str | None = None
) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["organization_id", column],
        [f"{target}.organization_id", f"{target}.id"],
        ondelete=ondelete,
        name=name,
    )


def _create_group_table() -> None:
    op.create_table(
        GROUP_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("teacher_id", sa.Integer(), nullable=False),
        sa.Column("room_id", sa.Integer(), nullable=False),
        sa.Column("subject_id", sa.Integer(), nullable=True),
        sa.Column("weekly_minutes", sa.Integer(), nullable=False),
        sa.Column("lessons_per_day", sa.SmallInteger(), nullable=False),
        sa.Column("starts_on", sa.Date(), nullable=True),
        sa.Column("ends_on", sa.Date(), nullable=True),
        sa.Column("class_count", sa.Integer(), nullable=False),
        sa.Column("created_by_membership_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="student_group_pkey"),
        _organization_fk(GROUP_TABLE),
        _tenant_fk("fk_student_group_teacher_org", "teacher_id", "teacher"),
        _tenant_fk("fk_student_group_room_org", "room_id", "room"),
        _tenant_fk("fk_student_group_subject_org", "subject_id", "subject"),
        sa.ForeignKeyConstraint(
            ["organization_id", "created_by_membership_id"],
            ["organization_membership.organization_id", "organization_membership.id"],
            ondelete="SET NULL (created_by_membership_id)",
            name="fk_student_group_created_by_membership_id_org",
        ),
        sa.UniqueConstraint("organization_id", "id", name="uq_student_group_org_id"),
        sa.CheckConstraint("length(trim(name)) > 0", name="ck_student_group_name"),
        sa.CheckConstraint(
            "weekly_minutes > 0 AND weekly_minutes <= 2400",
            name="ck_student_group_weekly_minutes",
        ),
        sa.CheckConstraint("lessons_per_day IN (1, 2)", name="ck_student_group_lessons_per_day"),
        sa.CheckConstraint("ends_on >= starts_on", name="ck_student_group_date_range"),
        sa.CheckConstraint("class_count >= 0", name="ck_student_group_class_count"),
    )
    op.create_index(
        "uq_student_group_org_name",
        GROUP_TABLE,
        ["organization_id", sa.text("lower(name)")],
        unique=True,
    )
    for column in ("teacher_id", "room_id", "subject_id"):
        op.create_index(f"ix_student_group_{column}", GROUP_TABLE, ["organization_id", column])
    _enable_tenant_rls_and_grants(GROUP_TABLE, "SELECT, INSERT, UPDATE, DELETE")


def _create_member_table() -> None:
    op.create_table(
        MEMBER_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("group_id", sa.Integer(), nullable=False),
        sa.Column("class_id", sa.Integer(), nullable=False),
        sa.Column("student_count", sa.Integer(), nullable=False),
        sa.Column("linked", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="student_group_class_pkey"),
        _organization_fk(MEMBER_TABLE),
        _tenant_fk("fk_student_group_class_group_org", "group_id", GROUP_TABLE, "CASCADE"),
        _tenant_fk("fk_student_group_class_class_org", "class_id", "class", "CASCADE"),
        sa.UniqueConstraint(
            "organization_id", "group_id", "class_id", name="uq_student_group_class_class"
        ),
        sa.CheckConstraint(
            "student_count >= 1 AND student_count <= 100",
            name="ck_student_group_class_student_count",
        ),
    )
    op.create_index(
        "ix_student_group_class_class_id", MEMBER_TABLE, ["organization_id", "class_id"]
    )
    _enable_tenant_rls_and_grants(MEMBER_TABLE, "SELECT, INSERT, UPDATE, DELETE")


def _create_lesson_table() -> None:
    op.create_table(
        LESSON_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("school_year_id", sa.Integer(), nullable=False),
        sa.Column("version_id", sa.Integer(), nullable=False),
        sa.Column("group_id", sa.Integer(), nullable=False),
        sa.Column("stable_key", sa.String(length=64), nullable=False),
        sa.Column("teacher_id", sa.Integer(), nullable=False),
        sa.Column("room_id", sa.Integer(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="scheduler_group_lesson_v1_pkey"),
        _organization_fk(LESSON_TABLE, ondelete=None),
        sa.ForeignKeyConstraint(
            ["organization_id", "school_year_id", "version_id"],
            [
                "scheduler_version_v1.organization_id",
                "scheduler_version_v1.school_year_id",
                "scheduler_version_v1.id",
            ],
            name="fk_scheduler_group_lesson_v1_version",
        ),
        _tenant_fk("fk_scheduler_group_lesson_v1_group", "group_id", GROUP_TABLE),
        _tenant_fk("fk_scheduler_group_lesson_v1_teacher", "teacher_id", "teacher"),
        _tenant_fk("fk_scheduler_group_lesson_v1_room", "room_id", "room"),
        sa.UniqueConstraint(
            "version_id", "stable_key", name="uq_scheduler_group_lesson_v1_stable_key"
        ),
        sa.CheckConstraint("ends_at > starts_at", name="ck_scheduler_group_lesson_v1_interval"),
        sa.CheckConstraint("length(trim(stable_key)) > 0", name="ck_scheduler_group_lesson_v1_key"),
    )
    op.create_index(
        "ix_scheduler_group_lesson_v1_group",
        LESSON_TABLE,
        ["organization_id", "group_id", "starts_at"],
    )
    _enable_tenant_rls_and_grants(LESSON_TABLE, "SELECT, INSERT")


def upgrade() -> None:
    _create_group_table()
    _create_member_table()
    _create_lesson_table()


def downgrade() -> None:
    op.drop_table(LESSON_TABLE)
    op.drop_table(MEMBER_TABLE)
    op.drop_table(GROUP_TABLE)
