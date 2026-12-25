"""Drop the empty legacy ``constraint`` table (S25).

Migration 0024 converted the rows of ``constraint`` into school rules and
availability marks and emptied the table. This migration locks the table,
refuses to drop it while any row remains, and drops the table with its sequence
and enum type. The downgrade restores the empty table exactly as at 0024.

Revision ID: 0025_drop_constraint
Revises: 0024_convert_constraints
"""

import sqlalchemy as sa

from alembic import op

revision = "0025_drop_constraint"
down_revision = "0024_convert_constraints"
branch_labels = None
depends_on = None

TABLE = 'public."constraint"'
ENUM = "public.constrainttype"
SEQUENCE = "public.constraint_id_seq"

CREATE_ENUM_SQL = """
CREATE TYPE public.constrainttype AS ENUM (
    'specific_room',
    'lock_time',
    'teacher_unavailable',
    'teacher_preferred'
)
"""

CREATE_TABLE_SQL = """
CREATE TABLE public."constraint" (
    id integer NOT NULL,
    organization_id integer NOT NULL,
    rule_type public.constrainttype NOT NULL,
    class_id integer,
    subject_id integer,
    teacher_id integer,
    room_id integer,
    timeslot_id integer,
    constraint_date date,
    day_of_week integer,
    CONSTRAINT ck_constraint_day CHECK (((day_of_week IS NULL) OR ((day_of_week >= 0) AND (day_of_week <= 6)))),
    CONSTRAINT ck_constraint_typed_shape CHECK ((((rule_type = 'specific_room'::public.constrainttype) AND (class_id IS NOT NULL) AND (subject_id IS NOT NULL) AND (room_id IS NOT NULL) AND (teacher_id IS NULL) AND (timeslot_id IS NULL) AND (constraint_date IS NULL) AND (day_of_week IS NULL)) OR ((rule_type = 'lock_time'::public.constrainttype) AND (class_id IS NOT NULL) AND (subject_id IS NOT NULL) AND (timeslot_id IS NOT NULL) AND (teacher_id IS NULL) AND (room_id IS NULL) AND (constraint_date IS NULL) AND (day_of_week IS NULL)) OR ((rule_type = 'teacher_preferred'::public.constrainttype) AND (teacher_id IS NOT NULL) AND (timeslot_id IS NOT NULL) AND (class_id IS NULL) AND (subject_id IS NULL) AND (room_id IS NULL) AND (constraint_date IS NULL) AND (day_of_week IS NULL)) OR ((rule_type = 'teacher_unavailable'::public.constrainttype) AND (teacher_id IS NOT NULL) AND (class_id IS NULL) AND (subject_id IS NULL) AND (room_id IS NULL) AND (((timeslot_id IS NOT NULL) AND (constraint_date IS NULL) AND (day_of_week IS NULL)) OR ((timeslot_id IS NULL) AND (constraint_date IS NOT NULL) AND (day_of_week IS NULL)) OR ((timeslot_id IS NULL) AND (constraint_date IS NULL) AND (day_of_week IS NOT NULL)) OR ((timeslot_id IS NOT NULL) AND (constraint_date IS NOT NULL) AND (day_of_week IS NULL))))))
)
"""

CREATE_SEQUENCE_SQL = """
CREATE SEQUENCE public.constraint_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
"""

FOREIGN_KEYS = (
    f"ALTER TABLE ONLY {TABLE} ADD CONSTRAINT constraint_class_id_fkey "
    "FOREIGN KEY (class_id) REFERENCES public.class(id)",
    f"ALTER TABLE ONLY {TABLE} ADD CONSTRAINT constraint_organization_id_fkey "
    "FOREIGN KEY (organization_id) REFERENCES public.organization(id) ON DELETE CASCADE",
    f"ALTER TABLE ONLY {TABLE} ADD CONSTRAINT constraint_room_id_fkey "
    "FOREIGN KEY (room_id) REFERENCES public.room(id)",
    f"ALTER TABLE ONLY {TABLE} ADD CONSTRAINT constraint_subject_id_fkey "
    "FOREIGN KEY (subject_id) REFERENCES public.subject(id)",
    f"ALTER TABLE ONLY {TABLE} ADD CONSTRAINT constraint_teacher_id_fkey "
    "FOREIGN KEY (teacher_id) REFERENCES public.teacher(id)",
    f"ALTER TABLE ONLY {TABLE} ADD CONSTRAINT constraint_timeslot_id_fkey "
    "FOREIGN KEY (timeslot_id) REFERENCES public.timeslot(id)",
    f"ALTER TABLE ONLY {TABLE} ADD CONSTRAINT fk_constraint_class_id_org "
    "FOREIGN KEY (organization_id, class_id) REFERENCES public.class(organization_id, id)",
    f"ALTER TABLE ONLY {TABLE} ADD CONSTRAINT fk_constraint_room_id_org "
    "FOREIGN KEY (organization_id, room_id) REFERENCES public.room(organization_id, id)",
    f"ALTER TABLE ONLY {TABLE} ADD CONSTRAINT fk_constraint_subject_id_org "
    "FOREIGN KEY (organization_id, subject_id) REFERENCES public.subject(organization_id, id)",
    f"ALTER TABLE ONLY {TABLE} ADD CONSTRAINT fk_constraint_teacher_id_org "
    "FOREIGN KEY (organization_id, teacher_id) REFERENCES public.teacher(organization_id, id)",
    f"ALTER TABLE ONLY {TABLE} ADD CONSTRAINT fk_constraint_timeslot_id_org "
    "FOREIGN KEY (organization_id, timeslot_id) REFERENCES public.timeslot(organization_id, id)",
)


def _create_empty_table() -> None:
    op.execute(CREATE_ENUM_SQL)
    op.execute(f"ALTER TYPE {ENUM} OWNER TO cronos_migrator")
    op.execute(CREATE_TABLE_SQL)
    op.execute(CREATE_SEQUENCE_SQL)
    op.execute(f"ALTER SEQUENCE {SEQUENCE} OWNER TO cronos_migrator")
    op.execute(f"ALTER SEQUENCE {SEQUENCE} OWNED BY {TABLE}.id")
    op.execute(
        f"ALTER TABLE ONLY {TABLE} ALTER COLUMN id SET DEFAULT nextval('{SEQUENCE}'::regclass)"
    )
    op.execute(f"ALTER TABLE {TABLE} OWNER TO cronos_migrator")
    op.execute(f"ALTER TABLE ONLY {TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE ONLY {TABLE} ADD CONSTRAINT constraint_pkey PRIMARY KEY (id)")
    op.execute(
        f"ALTER TABLE ONLY {TABLE} ADD CONSTRAINT uq_constraint_org_id UNIQUE (organization_id, id)"
    )
    op.execute(
        f"CREATE INDEX ix_constraint_organization_id ON {TABLE} USING btree (organization_id)"
    )
    for statement in FOREIGN_KEYS:
        op.execute(statement)
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {TABLE} TO cronos_app "
        "USING ((organization_id = app_security.current_organization_id())) "
        "WITH CHECK ((organization_id = app_security.current_organization_id()))"
    )
    op.execute(f"GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE {TABLE} TO cronos_app")
    op.execute(f"GRANT SELECT,USAGE ON SEQUENCE {SEQUENCE} TO cronos_app")
    op.execute(f"GRANT SELECT,USAGE ON SEQUENCE {SEQUENCE} TO cronos_auth_definer")


def upgrade() -> None:
    connection = op.get_bind()
    # The exclusive lock holds until this transaction drops the table, so the count cannot race.
    connection.execute(sa.text(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE"))
    row_count = connection.execute(sa.text(f"SELECT COUNT(*) FROM {TABLE}")).scalar_one()
    if row_count:
        raise RuntimeError(f'Cannot drop table "constraint": it still has {row_count} row(s).')
    op.execute(f"DROP TABLE {TABLE}")
    op.execute(f"DROP TYPE {ENUM}")


def downgrade() -> None:
    _create_empty_table()
