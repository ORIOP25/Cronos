"""School availability marks: Aulas, Adicionais and Cargos (W03, W04, W07, W08).

Replaces the four availability levels with school marks. ``availability.score``
and ``class_availability.score`` now hold Aulas 2, Adicionais 0 and (teachers
only) Cargos 3. A blank cell is a missing row of a resource whose
``availability_submitted`` is true. Existing rows on the ACTIVE and PENDING
grids are converted in SQL (F3-D22). Adds the teacher two-week alternation
(``availability.week``, ``teacher.availability_alternation_start``) and the
per-teacher lunch preference table.

Revision ID: 0017_availability_marks
Revises: 0016_partial_and_deadline_auth
"""

import sqlalchemy as sa

from alembic import op

revision = "0017_availability_marks"
down_revision = "0016_partial_and_deadline_auth"
branch_labels = None
depends_on = None

LUNCH_TABLE = "teacher_lunch_preference"
OLD_TEACHER_UNIQUE = "uq_teacher_timeslot_availability"
NEW_TEACHER_UNIQUE = "uq_teacher_timeslot_week_availability"

# Timeslots of the grids that are live today; other grids are history.
LIVE_SLOTS_SQL = """
    SELECT t.organization_id, t.id AS timeslot_id
    FROM public.timeslot t
    JOIN public.grid_version g
      ON g.organization_id = t.organization_id AND g.id = t.grid_version_id
    WHERE g.state IN ('ACTIVE', 'PENDING')
"""


def _enable_tenant_rls_and_grants(table: str) -> None:
    op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON public.{table} TO cronos_app "
        "USING ((organization_id = app_security.current_organization_id())) "
        "WITH CHECK ((organization_id = app_security.current_organization_id()))"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.{table} TO cronos_app")
    op.execute(f"GRANT SELECT, USAGE ON SEQUENCE public.{table}_id_seq TO cronos_app")


def _convert_to_marks(
    *,
    table: str,
    owner_table: str,
    owner_column: str,
    extra_preferred_sql: str,
    cargos_allowed: bool,
) -> None:
    """Convert one resource kind per F3-D22 on the live grids.

    A resource is submitted only with a real proposal: a live row that is not
    Neutro, or a Preferencial (a 2-row on any grid, or ``extra_preferred_sql``).
    Rows kept only by member sync are all Neutro: they are dropped and the
    resource stays without proposal. A submitted resource has every live
    timeslot rewritten, a missing row counting as Neutro.
    ``extra_preferred_sql`` lists (organization_id, owner id, timeslot id)
    preferences kept outside the table; its timeslots turn Neutro into Aulas.
    """
    old_scores = "(0, 2, 3)" if cargos_allowed else "(0, 2)"
    op.execute(
        f"""
        CREATE TEMP TABLE _marks_converted ON COMMIT DROP AS
        WITH live AS ({LIVE_SLOTS_SQL}),
        with_rows AS (
            SELECT DISTINCT a.organization_id, a.{owner_column} AS owner_id
            FROM public.{table} a
            JOIN live l ON l.organization_id = a.organization_id AND l.timeslot_id = a.timeslot_id
        ),
        extra_preferred AS ({extra_preferred_sql}),
        preferred AS (
            SELECT organization_id, owner_id FROM with_rows w
            WHERE EXISTS (
                SELECT 1 FROM public.{table} a
                WHERE a.organization_id = w.organization_id
                  AND a.{owner_column} = w.owner_id AND a.score = 2
            ) OR EXISTS (
                SELECT 1 FROM extra_preferred e
                WHERE e.organization_id = w.organization_id AND e.owner_id = w.owner_id
            )
        ),
        submitted AS (
            SELECT w.organization_id, w.owner_id FROM with_rows w
            WHERE EXISTS (
                SELECT 1 FROM public.{table} a
                JOIN live l ON l.organization_id = a.organization_id
                           AND l.timeslot_id = a.timeslot_id
                WHERE a.organization_id = w.organization_id
                  AND a.{owner_column} = w.owner_id AND a.score <> 1
            ) OR EXISTS (
                SELECT 1 FROM preferred p
                WHERE p.organization_id = w.organization_id AND p.owner_id = w.owner_id
            )
        ),
        cells AS (
            SELECT s.organization_id, s.owner_id, l.timeslot_id,
                   COALESCE(a.score, 1) AS old_score,
                   p.owner_id IS NOT NULL AS has_preferred,
                   EXISTS (
                       SELECT 1 FROM extra_preferred e
                       WHERE e.organization_id = s.organization_id
                         AND e.owner_id = s.owner_id AND e.timeslot_id = l.timeslot_id
                   ) AS on_preferred_slot
            FROM submitted s
            JOIN live l ON l.organization_id = s.organization_id
            LEFT JOIN public.{table} a
              ON a.organization_id = s.organization_id AND a.{owner_column} = s.owner_id
             AND a.timeslot_id = l.timeslot_id
            LEFT JOIN preferred p
              ON p.organization_id = s.organization_id AND p.owner_id = s.owner_id
        )
        SELECT organization_id, owner_id, timeslot_id,
               CASE
                   WHEN old_score = -1 THEN NULL
                   WHEN has_preferred AND old_score = 2 THEN 2
                   WHEN has_preferred AND old_score = 1 AND on_preferred_slot THEN 2
                   WHEN has_preferred THEN 0
                   WHEN old_score = 1 THEN 2
                   ELSE 0
               END AS new_score
        FROM cells
        """
    )
    op.execute(
        f"""
        DELETE FROM public.{table} a
        USING ({LIVE_SLOTS_SQL}) live
        WHERE live.organization_id = a.organization_id AND live.timeslot_id = a.timeslot_id
        """
    )
    op.execute(
        f"""
        INSERT INTO public.{table} (organization_id, {owner_column}, timeslot_id, score)
        SELECT organization_id, owner_id, timeslot_id, new_score
        FROM _marks_converted WHERE new_score IS NOT NULL
        """
    )
    # Neutro and Impossivel are no longer stored; history grids keep only valid marks.
    op.execute(f"DELETE FROM public.{table} WHERE score NOT IN {old_scores}")
    op.execute(
        f"""
        UPDATE public.{owner_table} o SET availability_submitted = true
        FROM _marks_converted c
        WHERE o.organization_id = c.organization_id AND o.id = c.owner_id
        """
    )
    op.execute("DROP TABLE _marks_converted")


def _restore_blank_cells_as_impossible(*, table: str, owner_table: str, owner_column: str) -> None:
    op.execute(
        f"""
        INSERT INTO public.{table} (organization_id, {owner_column}, timeslot_id, score)
        SELECT o.organization_id, o.id, l.timeslot_id, -1
        FROM public.{owner_table} o
        JOIN ({LIVE_SLOTS_SQL}) l ON l.organization_id = o.organization_id
        WHERE o.availability_submitted
          AND NOT EXISTS (
              SELECT 1 FROM public.{table} a
              WHERE a.organization_id = o.organization_id
                AND a.{owner_column} = o.id AND a.timeslot_id = l.timeslot_id
          )
        """
    )


def upgrade() -> None:
    op.add_column(
        "teacher",
        sa.Column(
            "availability_submitted", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
    )
    op.add_column("teacher", sa.Column("availability_alternation_start", sa.Date(), nullable=True))
    op.add_column(
        "class",
        sa.Column(
            "availability_submitted", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
    )
    op.add_column(
        "availability",
        sa.Column("week", sa.SmallInteger(), server_default=sa.text("1"), nullable=False),
    )

    _convert_to_marks(
        table="availability",
        owner_table="teacher",
        owner_column="teacher_id",
        extra_preferred_sql="""
            SELECT c.organization_id, c.teacher_id AS owner_id, c.timeslot_id
            FROM public."constraint" c WHERE c.rule_type = 'teacher_preferred'
        """,
        cargos_allowed=True,
    )
    _convert_to_marks(
        table="class_availability",
        owner_table="class",
        owner_column="class_id",
        extra_preferred_sql="SELECT NULL::int AS organization_id, NULL::int AS owner_id, "
        "NULL::int AS timeslot_id WHERE false",
        cargos_allowed=False,
    )

    op.create_check_constraint("ck_availability_score", "availability", "score IN (0, 2, 3)")
    op.create_check_constraint("ck_availability_week", "availability", "week IN (1, 2)")
    op.drop_constraint(OLD_TEACHER_UNIQUE, "availability", type_="unique")
    op.create_unique_constraint(
        NEW_TEACHER_UNIQUE, "availability", ["organization_id", "teacher_id", "timeslot_id", "week"]
    )
    op.drop_constraint("ck_class_availability_score", "class_availability", type_="check")
    op.create_check_constraint(
        "ck_class_availability_score", "class_availability", "score IN (0, 2)"
    )

    op.create_table(
        LUNCH_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("teacher_id", sa.Integer(), nullable=False),
        sa.Column("weekday", sa.SmallInteger(), nullable=False),
        sa.Column("week", sa.SmallInteger(), nullable=False),
        sa.Column("start_time", sa.Time(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="teacher_lunch_preference_pkey"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organization.id"],
            ondelete="CASCADE",
            name="teacher_lunch_preference_organization_id_fkey",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "teacher_id"],
            ["teacher.organization_id", "teacher.id"],
            ondelete="CASCADE",
            name="fk_teacher_lunch_preference_teacher_org",
        ),
        sa.UniqueConstraint(
            "organization_id",
            "teacher_id",
            "weekday",
            "week",
            name="uq_teacher_lunch_preference_slot",
        ),
        sa.CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_teacher_lunch_preference_weekday"),
        sa.CheckConstraint("week IN (1, 2)", name="ck_teacher_lunch_preference_week"),
    )
    _enable_tenant_rls_and_grants(LUNCH_TABLE)


def downgrade() -> None:
    op.drop_table(LUNCH_TABLE)
    op.execute("DELETE FROM public.availability WHERE week = 2")

    op.drop_constraint("ck_availability_score", "availability", type_="check")
    op.drop_constraint("ck_availability_week", "availability", type_="check")
    op.drop_constraint("ck_class_availability_score", "class_availability", type_="check")
    # Cargos has no old level: it becomes Evitar. Neutro is lost.
    op.execute("UPDATE public.availability SET score = 0 WHERE score = 3")
    _restore_blank_cells_as_impossible(
        table="availability", owner_table="teacher", owner_column="teacher_id"
    )
    _restore_blank_cells_as_impossible(
        table="class_availability", owner_table="class", owner_column="class_id"
    )
    op.create_check_constraint(
        "ck_class_availability_score", "class_availability", "score IN (-1, 0, 2)"
    )

    op.drop_constraint(NEW_TEACHER_UNIQUE, "availability", type_="unique")
    op.create_unique_constraint(
        OLD_TEACHER_UNIQUE, "availability", ["organization_id", "teacher_id", "timeslot_id"]
    )
    op.drop_column("availability", "week")
    op.drop_column("class", "availability_submitted")
    op.drop_column("teacher", "availability_alternation_start")
    op.drop_column("teacher", "availability_submitted")
