"""Per-class module values and the teacher recorded on each lesson.

``scheduler_lesson_v1.teacher_id`` is filled from the assignment and stays
nullable: this migration runs before the new code, and the old code still writes
lessons without a teacher. A later migration makes it NOT NULL.

``class_subject_module`` gains an optional teacher, hours and order. A NULL value
inherits (the subject link teacher, the catalogue hours and order), so every
existing school keeps its plan. ``cronos_app`` now needs ``UPDATE`` on that table.

An assignment is unique per class, subject and teacher, so one subject can have
several teachers. The requirement sequence check is deferred, so a transaction
can swap the order of two modules.

Revision ID: 0013_class_module_values
Revises: 0012_teacher_process_switches
"""

import sqlalchemy as sa

from alembic import op

revision = "0013_class_module_values"
down_revision = "0012_teacher_process_switches"
branch_labels = None
depends_on = None

LESSON_TEACHER_FK = "fk_scheduler_lesson_v1_teacher"
MODULE_TEACHER_FK = "fk_class_subject_module_teacher_org"
MODULE_TEACHER_INDEX = "ix_class_subject_module_organization_id_teacher_id"
ASSIGNMENT_BY_CLASS_SUBJECT = "uq_curricular_assignment_class_subject"
ASSIGNMENT_BY_CLASS_SUBJECT_TEACHER = "uq_curricular_assignment_class_subject_teacher"
SEQUENCE_UNIQUE = "uq_curricular_requirement_sequence"


def upgrade() -> None:
    op.add_column("scheduler_lesson_v1", sa.Column("teacher_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        LESSON_TEACHER_FK,
        "scheduler_lesson_v1",
        "teacher",
        ["organization_id", "teacher_id"],
        ["organization_id", "id"],
    )
    # Runs as cronos_migrator, which bypasses the forced row-level security.
    op.execute(
        "UPDATE public.scheduler_lesson_v1 l SET teacher_id = a.teacher_id "
        "FROM public.curricular_assignment a "
        "WHERE a.organization_id = l.organization_id AND a.id = l.assignment_id"
    )

    op.add_column("class_subject_module", sa.Column("teacher_id", sa.Integer(), nullable=True))
    op.add_column(
        "class_subject_module", sa.Column("required_minutes", sa.Integer(), nullable=True)
    )
    op.add_column("class_subject_module", sa.Column("order", sa.Integer(), nullable=True))
    op.create_foreign_key(
        MODULE_TEACHER_FK,
        "class_subject_module",
        "teacher",
        ["organization_id", "teacher_id"],
        ["organization_id", "id"],
    )
    op.create_index(MODULE_TEACHER_INDEX, "class_subject_module", ["organization_id", "teacher_id"])
    op.create_check_constraint(
        "ck_class_subject_module_required_minutes",
        "class_subject_module",
        "required_minutes IS NULL OR required_minutes > 0",
    )
    op.create_check_constraint(
        "ck_class_subject_module_order_nonnegative",
        "class_subject_module",
        '"order" IS NULL OR "order" >= 0',
    )
    op.execute("GRANT UPDATE ON TABLE public.class_subject_module TO cronos_app")

    op.drop_constraint(ASSIGNMENT_BY_CLASS_SUBJECT, "curricular_assignment", type_="unique")
    op.create_unique_constraint(
        ASSIGNMENT_BY_CLASS_SUBJECT_TEACHER,
        "curricular_assignment",
        ["organization_id", "school_year_id", "class_id", "subject_id", "teacher_id"],
    )

    op.drop_constraint(SEQUENCE_UNIQUE, "curricular_requirement", type_="unique")
    op.create_unique_constraint(
        SEQUENCE_UNIQUE,
        "curricular_requirement",
        ["assignment_id", "sequence"],
        deferrable=True,
        initially="DEFERRED",
    )


def downgrade() -> None:
    connection = op.get_bind()
    split = connection.execute(
        sa.text(
            "SELECT count(*) FROM (SELECT 1 FROM public.curricular_assignment "
            "GROUP BY organization_id, school_year_id, class_id, subject_id "
            "HAVING count(*) > 1) AS grouped"
        )
    ).scalar_one()
    if split:
        raise RuntimeError(
            f"Cannot downgrade: {split} class subject(s) have more than one teacher assignment. "
            "Nothing is changed automatically."
        )
    customised = connection.execute(
        sa.text(
            "SELECT count(*) FROM public.class_subject_module "
            'WHERE teacher_id IS NOT NULL OR required_minutes IS NOT NULL OR "order" IS NOT NULL'
        )
    ).scalar_one()
    if customised:
        raise RuntimeError(
            f"Cannot downgrade: {customised} class module(s) have their own teacher, hours or "
            "order. Nothing is changed automatically."
        )

    op.drop_constraint(SEQUENCE_UNIQUE, "curricular_requirement", type_="unique")
    op.create_unique_constraint(
        SEQUENCE_UNIQUE, "curricular_requirement", ["assignment_id", "sequence"]
    )

    op.drop_constraint(ASSIGNMENT_BY_CLASS_SUBJECT_TEACHER, "curricular_assignment", type_="unique")
    op.create_unique_constraint(
        ASSIGNMENT_BY_CLASS_SUBJECT,
        "curricular_assignment",
        ["organization_id", "school_year_id", "class_id", "subject_id"],
    )

    op.execute("REVOKE UPDATE ON TABLE public.class_subject_module FROM cronos_app")
    op.drop_constraint("ck_class_subject_module_order_nonnegative", "class_subject_module")
    op.drop_constraint("ck_class_subject_module_required_minutes", "class_subject_module")
    op.drop_index(MODULE_TEACHER_INDEX, table_name="class_subject_module")
    op.drop_constraint(MODULE_TEACHER_FK, "class_subject_module", type_="foreignkey")
    op.drop_column("class_subject_module", "order")
    op.drop_column("class_subject_module", "required_minutes")
    op.drop_column("class_subject_module", "teacher_id")

    op.drop_constraint(LESSON_TEACHER_FK, "scheduler_lesson_v1", type_="foreignkey")
    op.drop_column("scheduler_lesson_v1", "teacher_id")
