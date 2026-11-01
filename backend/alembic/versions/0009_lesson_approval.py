"""Lesson approval: submitted and rejected lessons, and the weekly timesheet removal.

A teacher submits a lesson and the administrator approves it (COMPLETED) or
rejects it (REJECTED, with a reason). Both lesson-log tables gain the review
columns. The weekly timesheet table and its enum are dropped.

PostgreSQL cannot remove enum values, so downgrade keeps the ``lessonlogstatus``
values added here. Downgrade fails when a scheduler lesson still holds
SUBMITTED or REJECTED, because the restored check constraint rejects them.

Revision ID: 0009_lesson_approval
Revises: 0008_schedule_priorities
"""

from alembic import op

revision = "0009_lesson_approval"
down_revision = "0008_schedule_priorities"
branch_labels = None
depends_on = None

REVIEW_COLUMNS_SQL = """
    ALTER TABLE public.{table} ADD COLUMN reviewed_at timestamp with time zone;
    ALTER TABLE public.{table} ADD COLUMN reviewed_by_membership_id integer;
    ALTER TABLE public.{table} ADD COLUMN rejection_reason character varying(500);
"""

TIMESHEET_TABLE_SQL = """
CREATE TYPE public.timesheetstatus AS ENUM ('OPEN', 'SUBMITTED', 'APPROVED');

ALTER TYPE public.timesheetstatus OWNER TO cronos_migrator;

CREATE TABLE public.teacher_weekly_timesheet (
    id integer NOT NULL,
    organization_id integer NOT NULL,
    teacher_id integer NOT NULL,
    week_start_date date NOT NULL,
    status public.timesheetstatus NOT NULL,
    submitted_at timestamp with time zone,
    approved_at timestamp with time zone,
    approved_by_membership_id integer,
    created_at timestamp with time zone NOT NULL
);

ALTER TABLE ONLY public.teacher_weekly_timesheet FORCE ROW LEVEL SECURITY;

ALTER TABLE public.teacher_weekly_timesheet OWNER TO cronos_migrator;

CREATE SEQUENCE public.teacher_weekly_timesheet_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.teacher_weekly_timesheet_id_seq OWNER TO cronos_migrator;

ALTER SEQUENCE public.teacher_weekly_timesheet_id_seq OWNED BY public.teacher_weekly_timesheet.id;

ALTER TABLE ONLY public.teacher_weekly_timesheet ALTER COLUMN id SET DEFAULT nextval('public.teacher_weekly_timesheet_id_seq'::regclass);

ALTER TABLE ONLY public.teacher_weekly_timesheet ADD CONSTRAINT teacher_weekly_timesheet_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.teacher_weekly_timesheet ADD CONSTRAINT uq_teacher_weekly_timesheet UNIQUE (organization_id, teacher_id, week_start_date);

ALTER TABLE ONLY public.teacher_weekly_timesheet ADD CONSTRAINT uq_teacher_weekly_timesheet_org_id UNIQUE (organization_id, id);

CREATE INDEX ix_teacher_weekly_timesheet_organization_id ON public.teacher_weekly_timesheet USING btree (organization_id);

CREATE INDEX ix_teacher_weekly_timesheet_teacher_id ON public.teacher_weekly_timesheet USING btree (teacher_id);

CREATE INDEX ix_timesheet_org_week ON public.teacher_weekly_timesheet USING btree (organization_id, week_start_date);

ALTER TABLE ONLY public.teacher_weekly_timesheet ADD CONSTRAINT fk_teacher_weekly_timesheet_approved_by_membership_id_org FOREIGN KEY (organization_id, approved_by_membership_id) REFERENCES public.organization_membership(organization_id, id);

ALTER TABLE ONLY public.teacher_weekly_timesheet ADD CONSTRAINT fk_teacher_weekly_timesheet_teacher_id_org FOREIGN KEY (organization_id, teacher_id) REFERENCES public.teacher(organization_id, id);

ALTER TABLE ONLY public.teacher_weekly_timesheet ADD CONSTRAINT teacher_weekly_timesheet_approved_by_membership_id_fkey FOREIGN KEY (approved_by_membership_id) REFERENCES public.organization_membership(id) ON DELETE SET NULL;

ALTER TABLE ONLY public.teacher_weekly_timesheet ADD CONSTRAINT teacher_weekly_timesheet_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organization(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.teacher_weekly_timesheet ADD CONSTRAINT teacher_weekly_timesheet_teacher_id_fkey FOREIGN KEY (teacher_id) REFERENCES public.teacher(id) ON DELETE CASCADE;

ALTER TABLE public.teacher_weekly_timesheet ENABLE ROW LEVEL SECURITY;

CREATE POLICY tenant_isolation ON public.teacher_weekly_timesheet TO cronos_app USING ((organization_id = app_security.current_organization_id())) WITH CHECK ((organization_id = app_security.current_organization_id()));

GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE public.teacher_weekly_timesheet TO cronos_app;

GRANT SELECT,USAGE ON SEQUENCE public.teacher_weekly_timesheet_id_seq TO cronos_app;

GRANT SELECT,USAGE ON SEQUENCE public.teacher_weekly_timesheet_id_seq TO cronos_auth_definer;
"""


def upgrade() -> None:
    op.execute("ALTER TYPE public.lessonlogstatus ADD VALUE IF NOT EXISTS 'SUBMITTED'")
    op.execute("ALTER TYPE public.lessonlogstatus ADD VALUE IF NOT EXISTS 'REJECTED'")

    op.execute(REVIEW_COLUMNS_SQL.format(table="lesson_log"))
    op.create_foreign_key(
        "lesson_log_reviewed_by_membership_id_fkey",
        "lesson_log",
        "organization_membership",
        ["reviewed_by_membership_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.execute(REVIEW_COLUMNS_SQL.format(table="scheduler_lesson_log_v1"))
    op.create_foreign_key(
        "fk_scheduler_lesson_log_v1_reviewer_org",
        "scheduler_lesson_log_v1",
        "organization_membership",
        ["organization_id", "reviewed_by_membership_id"],
        ["organization_id", "id"],
    )
    op.drop_constraint(
        "ck_scheduler_lesson_log_v1_status", "scheduler_lesson_log_v1", type_="check"
    )
    op.create_check_constraint(
        "ck_scheduler_lesson_log_v1_status",
        "scheduler_lesson_log_v1",
        "status IN ('COMPLETED', 'OCCURRENCE', 'REVOKED', 'SUBMITTED', 'REJECTED')",
    )

    op.drop_table("teacher_weekly_timesheet")
    op.execute("DROP TYPE public.timesheetstatus")


def downgrade() -> None:
    op.execute(TIMESHEET_TABLE_SQL)

    op.drop_constraint(
        "ck_scheduler_lesson_log_v1_status", "scheduler_lesson_log_v1", type_="check"
    )
    op.create_check_constraint(
        "ck_scheduler_lesson_log_v1_status",
        "scheduler_lesson_log_v1",
        "status IN ('COMPLETED', 'OCCURRENCE', 'REVOKED')",
    )
    op.drop_constraint(
        "fk_scheduler_lesson_log_v1_reviewer_org", "scheduler_lesson_log_v1", type_="foreignkey"
    )
    op.drop_column("scheduler_lesson_log_v1", "rejection_reason")
    op.drop_column("scheduler_lesson_log_v1", "reviewed_by_membership_id")
    op.drop_column("scheduler_lesson_log_v1", "reviewed_at")

    op.drop_constraint(
        "lesson_log_reviewed_by_membership_id_fkey", "lesson_log", type_="foreignkey"
    )
    op.drop_column("lesson_log", "rejection_reason")
    op.drop_column("lesson_log", "reviewed_by_membership_id")
    op.drop_column("lesson_log", "reviewed_at")
