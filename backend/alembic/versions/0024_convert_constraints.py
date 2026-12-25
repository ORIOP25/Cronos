"""Convert the old ``constraint`` table into school rules and teacher marks (S24a, F4-R41).

Each old constraint becomes one HARD school rule with ``weekdays``/``dates`` and
hours, or, for ``teacher_preferred``, the equivalent week-1 availability marks.
Rules that duplicate the same meaning (copies a grid change made for the ACTIVE
and PENDING grids with the same weekday and hours) merge into one rule, ordered
by old id. A row whose timeslot cannot act today becomes an OFF rule instead of
starting to act; one of a grid that waits for approval becomes a rule to confirm. The ``constraint`` table stays and is emptied.

No table is created here: the forced RLS policies and grants of ``school_rule``,
``school_rule_target`` and ``availability`` (0017, 0020) stay as they are.

Revision ID: 0024_convert_constraints
Revises: 0023_student_groups
"""

from alembic import op

revision = "0024_convert_constraints"
down_revision = "0023_student_groups"
branch_labels = None
depends_on = None

# The status a rule gets from its timeslot. Only the ACTIVE grid acts today. A rule
# keeps hours and not a grid, so the hours of a PENDING grid would act too early:
# the school confirms them. Unversioned rows keep the legacy fallback and act only
# when no ACTIVE grid version has timeslots.
TIMESLOT_STATUS_SQL = """
CREATE TEMP TABLE _s24_timeslot ON COMMIT DROP AS
SELECT t.organization_id,
       t.id AS timeslot_id,
       t.day_of_week,
       t.start_time,
       t.end_time,
       CASE
           WHEN g.state = 'ACTIVE' THEN 'ACTIVE'
           WHEN g.state = 'PENDING' THEN 'TO_CONFIRM'
           WHEN t.grid_version_id IS NULL AND NOT EXISTS (
               SELECT 1
               FROM public.grid_version active_grid
               JOIN public.timeslot active_slot
                 ON active_slot.organization_id = active_grid.organization_id
                AND active_slot.grid_version_id = active_grid.id
               WHERE active_grid.organization_id = t.organization_id
                 AND active_grid.state = 'ACTIVE'
           ) THEN 'ACTIVE'
           ELSE 'OFF'
       END AS status
FROM public.timeslot t
LEFT JOIN public.grid_version g
  ON g.organization_id = t.organization_id AND g.id = t.grid_version_id
"""

PREFERRED_TEACHERS_SQL = """
CREATE TEMP TABLE _s24_preferred_teacher ON COMMIT DROP AS
SELECT DISTINCT c.organization_id, c.teacher_id
FROM public."constraint" c
JOIN public.teacher te
  ON te.organization_id = c.organization_id AND te.id = c.teacher_id
WHERE c.rule_type = 'teacher_preferred'
  AND te.availability_submitted = false
"""

# Preferred blocks are free (Aulas, score 2); every other block is Adicionais
# (score 0). Every timeslot gets a mark: a submitted teacher without one is blocked.
# A teacher who already submitted keeps its marks: a preferred row has no effect.
PREFERRED_MARKS_SQL = """
INSERT INTO public.availability (organization_id, teacher_id, timeslot_id, week, score)
SELECT p.organization_id,
       p.teacher_id,
       t.timeslot_id,
       1,
       CASE WHEN EXISTS (
           SELECT 1
           FROM public."constraint" c
           WHERE c.organization_id = p.organization_id
             AND c.rule_type = 'teacher_preferred'
             AND c.teacher_id = p.teacher_id
             AND c.timeslot_id = t.timeslot_id
       ) THEN 2 ELSE 0 END
FROM _s24_preferred_teacher p
JOIN _s24_timeslot t ON t.organization_id = p.organization_id
ORDER BY p.organization_id, p.teacher_id, t.timeslot_id
"""

CANDIDATE_RULES_SQL = """
CREATE TEMP TABLE _s24_rule ON COMMIT DROP AS
WITH candidates AS (
    SELECT c.id AS source_id,
           c.organization_id,
           'UNAVAILABLE'::text AS kind,
           CASE
               WHEN c.timeslot_id IS NULL THEN 'ACTIVE'
               WHEN (EXTRACT(ISODOW FROM c.constraint_date)::int - 1) <> t.day_of_week
               THEN 'OFF'
               ELSE t.status
           END AS status,
           CASE
               WHEN c.timeslot_id IS NULL AND c.day_of_week IS NOT NULL
               THEN ARRAY[c.day_of_week::smallint]
               WHEN c.timeslot_id IS NOT NULL AND c.constraint_date IS NULL
               THEN ARRAY[t.day_of_week::smallint]
               ELSE NULL
           END AS weekdays,
           CASE
               WHEN c.constraint_date IS NOT NULL THEN ARRAY[c.constraint_date]
               ELSE NULL
           END AS dates,
           t.start_time,
           t.end_time,
           1 AS target_count,
           c.teacher_id,
           NULL::int AS class_id,
           NULL::int AS subject_id,
           NULL::int AS room_id
    FROM public."constraint" c
    LEFT JOIN _s24_timeslot t
      ON t.organization_id = c.organization_id AND t.timeslot_id = c.timeslot_id
    WHERE c.rule_type = 'teacher_unavailable'
    UNION ALL
    SELECT c.id,
           c.organization_id,
           'ROOM_REQUIRED',
           'ACTIVE',
           NULL::smallint[],
           NULL::date[],
           NULL::time,
           NULL::time,
           3,
           NULL::int,
           c.class_id,
           c.subject_id,
           c.room_id
    FROM public."constraint" c
    WHERE c.rule_type = 'specific_room'
    UNION ALL
    SELECT c.id,
           c.organization_id,
           'FIXED_LESSON',
           t.status,
           ARRAY[t.day_of_week::smallint],
           NULL::date[],
           t.start_time,
           t.end_time,
           3,
           l.teacher_id,
           c.class_id,
           c.subject_id,
           NULL::int
    FROM public."constraint" c
    JOIN _s24_timeslot t
      ON t.organization_id = c.organization_id AND t.timeslot_id = c.timeslot_id
    LEFT JOIN LATERAL (
        SELECT csl.teacher_id
        FROM public.class_subject_link csl
        WHERE csl.organization_id = c.organization_id
          AND csl.class_id = c.class_id
          AND csl.subject_id = c.subject_id
          AND csl.teacher_id IS NOT NULL
        ORDER BY csl.id
        LIMIT 1
    ) l ON true
    WHERE c.rule_type = 'lock_time'
),
grouped AS (
    SELECT MIN(source_id) AS source_id,
           organization_id,
           kind,
           CASE
               WHEN bool_or(status = 'ACTIVE') THEN 'ACTIVE'
               WHEN bool_or(status = 'TO_CONFIRM') THEN 'TO_CONFIRM'
               ELSE 'OFF'
           END AS status,
           weekdays,
           dates,
           start_time,
           end_time,
           target_count,
           teacher_id,
           class_id,
           subject_id,
           room_id
    FROM candidates
    GROUP BY organization_id, kind, weekdays, dates, start_time, end_time,
             target_count, teacher_id, class_id, subject_id, room_id
),
numbered AS (
    SELECT g.*,
           row_number() OVER (ORDER BY g.source_id) AS seq
    FROM grouped g
),
base AS (
    SELECT GREATEST(
        COALESCE((SELECT MAX(id) FROM public.school_rule), 0),
        CASE WHEN (SELECT is_called FROM public.school_rule_id_seq)
             THEN (SELECT last_value FROM public.school_rule_id_seq)
             ELSE 0
        END
    ) AS start_id
)
SELECT (base.start_id + numbered.seq)::int AS rule_id,
       numbered.organization_id,
       numbered.kind,
       numbered.status,
       numbered.weekdays,
       numbered.dates,
       numbered.start_time,
       numbered.end_time,
       numbered.target_count,
       numbered.teacher_id,
       numbered.class_id,
       numbered.subject_id,
       numbered.room_id
FROM numbered
CROSS JOIN base
"""

INSERT_RULES_SQL = """
INSERT INTO public.school_rule (
    id, organization_id, kind, strength, status, starts_on, ends_on, weekdays, dates,
    repeat_weeks, repeat_anchor, start_time, end_time, params, target_count,
    created_by_membership_id, created_at, updated_at
)
SELECT rule_id,
       organization_id,
       kind,
       'HARD',
       status,
       NULL,
       NULL,
       weekdays,
       dates,
       1,
       NULL,
       start_time,
       end_time,
       '{}'::jsonb,
       target_count,
       NULL,
       now(),
       now()
FROM _s24_rule
ORDER BY rule_id
"""

ADVANCE_RULE_SEQUENCE_SQL = """
SELECT setval('public.school_rule_id_seq', MAX(rule_id))
FROM _s24_rule
HAVING COUNT(*) > 0
"""

INSERT_TARGETS_SQL = """
INSERT INTO public.school_rule_target (
    organization_id, rule_id, role, teacher_id, class_id, subject_id, room_id
)
SELECT organization_id, rule_id, 'INCLUDE', teacher_id, class_id, subject_id, room_id
FROM (
    SELECT organization_id, rule_id, 1 AS kind_order,
           teacher_id, NULL::int AS class_id, NULL::int AS subject_id, NULL::int AS room_id
    FROM _s24_rule
    WHERE teacher_id IS NOT NULL
    UNION ALL
    SELECT organization_id, rule_id, 2,
           NULL, class_id, NULL, NULL
    FROM _s24_rule
    WHERE class_id IS NOT NULL
    UNION ALL
    SELECT organization_id, rule_id, 3,
           NULL, NULL, subject_id, NULL
    FROM _s24_rule
    WHERE subject_id IS NOT NULL
    UNION ALL
    SELECT organization_id, rule_id, 4,
           NULL, NULL, NULL, room_id
    FROM _s24_rule
    WHERE room_id IS NOT NULL
) targets
ORDER BY rule_id, kind_order
"""


def _convert_preferred_teachers() -> None:
    op.execute(PREFERRED_TEACHERS_SQL)
    op.execute(
        """
        DELETE FROM public.availability a
        USING _s24_preferred_teacher p
        WHERE a.organization_id = p.organization_id AND a.teacher_id = p.teacher_id
        """
    )
    op.execute(PREFERRED_MARKS_SQL)
    op.execute(
        """
        UPDATE public.teacher te
        SET availability_submitted = true
        FROM _s24_preferred_teacher p
        WHERE te.organization_id = p.organization_id AND te.id = p.teacher_id
        """
    )


def _convert_rules() -> None:
    op.execute(CANDIDATE_RULES_SQL)
    op.execute(INSERT_RULES_SQL)
    op.execute(ADVANCE_RULE_SEQUENCE_SQL)
    op.execute(INSERT_TARGETS_SQL)


def upgrade() -> None:
    op.execute(TIMESLOT_STATUS_SQL)
    _convert_preferred_teachers()
    _convert_rules()
    op.execute('DELETE FROM public."constraint"')


def downgrade() -> None:
    # Nothing to undo: the converted rules stay, because the previous code
    # already reads school rules; the old constraints are not restored.
    pass
