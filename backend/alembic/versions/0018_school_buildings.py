"""School buildings and class building days (W12, W13, W19, W26).

Creates ``school_building`` and ``class_building_day`` with forced RLS and
composite tenant foreign keys. Every existing school receives the default
``Edifício 1`` (``E1``); grid versions, rooms and classes point at it, and the
ACTIVE/PENDING grid-version uniqueness becomes per building (ACTIVE by
effective date, so date-effective history keeps working). Adds
``organization_grid_settings.travel_minutes`` with the school default of 30.

The triggers fill an omitted ``building_id`` with the school's first building
so older writers and fixtures keep the school invariant (F3-D02). The API and
services always validate and pass the building explicitly.

Downgrade refuses while any school has more than one building.

Revision ID: 0018_school_buildings
Revises: 0017_availability_marks
"""

import sqlalchemy as sa

from alembic import op

revision = "0018_school_buildings"
down_revision = "0017_availability_marks"
branch_labels = None
depends_on = None

BUILDING_TABLE = "school_building"
DAY_TABLE = "class_building_day"
DEFAULT_BUILDING_NAME = "Edifício 1"
DEFAULT_BUILDING_CODE = "E1"
BUILDING_TABLES = ("grid_version", "room", "class")
ACTIVE_INDEX = "uq_grid_version_active_org_building"
PENDING_INDEX = "uq_grid_version_pending_org_building"
TRAVEL_CHECK = "ck_organization_grid_settings_travel_minutes"

TENANT_HARDENING_SQL = """
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.{table} TO cronos_app;
GRANT SELECT, USAGE ON SEQUENCE public.{table}_id_seq TO cronos_app;
"""

DEFAULT_BUILDING_FUNCTION_SQL = """
CREATE FUNCTION app_security.default_building_id(requested_organization_id integer)
    RETURNS integer
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public'
    AS $$
DECLARE
  found_id integer;
BEGIN
  SELECT id INTO found_id FROM public.school_building
  WHERE organization_id = requested_organization_id
  ORDER BY sort_order, id
  LIMIT 1;
  IF found_id IS NULL THEN
    INSERT INTO public.school_building (organization_id, name, code, has_own_grid, sort_order)
    VALUES (requested_organization_id, 'Edifício 1', 'E1', true, 0)
    ON CONFLICT (organization_id, code) DO NOTHING;
    SELECT id INTO found_id FROM public.school_building
    WHERE organization_id = requested_organization_id AND code = 'E1';
  END IF;
  RETURN found_id;
END;
$$;
REVOKE ALL ON FUNCTION app_security.default_building_id(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_security.default_building_id(integer) TO cronos_app;

-- ponytail: drop trg_fn_default_building_id in S9/S12 once
-- grid_change_service.py and all writers pass building_id explicitly.
CREATE FUNCTION app_security.trg_fn_default_building_id()
    RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'public'
    AS $$
BEGIN
  IF NEW.building_id IS NULL THEN
    NEW.building_id := app_security.default_building_id(NEW.organization_id);
  END IF;
  RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION app_security.trg_fn_default_building_id() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_security.trg_fn_default_building_id() TO cronos_app;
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


def _create_building_table() -> None:
    op.create_table(
        BUILDING_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("code", sa.String(length=20), nullable=False),
        sa.Column(
            "has_own_grid",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "sort_order",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="school_building_pkey"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organization.id"],
            ondelete="CASCADE",
            name="school_building_organization_id_fkey",
        ),
        sa.UniqueConstraint("organization_id", "id", name="uq_school_building_org_id"),
        sa.UniqueConstraint("organization_id", "code", name="uq_school_building_org_code"),
        sa.UniqueConstraint("organization_id", "name", name="uq_school_building_org_name"),
    )
    op.create_index("ix_school_building_organization_id", BUILDING_TABLE, ["organization_id"])
    _enable_tenant_rls_and_grants(BUILDING_TABLE)


def _seed_default_buildings() -> None:
    op.execute(
        f"INSERT INTO public.{BUILDING_TABLE} "
        "(organization_id, name, code, has_own_grid, sort_order) "
        f"SELECT id, '{DEFAULT_BUILDING_NAME}', '{DEFAULT_BUILDING_CODE}', true, 0 "
        "FROM public.organization"
    )


def _create_day_table() -> None:
    op.create_table(
        DAY_TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("class_id", sa.Integer(), nullable=False),
        sa.Column("building_id", sa.Integer(), nullable=False),
        sa.Column("weekday", sa.SmallInteger(), nullable=False),
        sa.Column("valid_from", sa.Date(), nullable=True),
        sa.Column("valid_until", sa.Date(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="class_building_day_pkey"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organization.id"],
            ondelete="CASCADE",
            name="class_building_day_organization_id_fkey",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "class_id"],
            ["class.organization_id", "class.id"],
            ondelete="CASCADE",
            name="fk_class_building_day_class_org",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "building_id"],
            [f"{BUILDING_TABLE}.organization_id", f"{BUILDING_TABLE}.id"],
            ondelete="CASCADE",
            name="fk_class_building_day_building_org",
        ),
        sa.CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_class_building_day_weekday"),
        sa.CheckConstraint(
            "valid_from IS NULL OR valid_until IS NULL OR valid_from <= valid_until",
            name="ck_class_building_day_date_range",
        ),
    )
    op.create_index(
        "ix_class_building_day_class_weekday",
        DAY_TABLE,
        ["organization_id", "class_id", "weekday"],
    )
    _enable_tenant_rls_and_grants(DAY_TABLE)


def _attach_default_building_to(table: str) -> None:
    op.add_column(table, sa.Column("building_id", sa.Integer(), nullable=True))
    op.execute(
        f"UPDATE public.{table} AS target SET building_id = building.id "
        f"FROM public.{BUILDING_TABLE} AS building "
        "WHERE building.organization_id = target.organization_id "
        f"AND building.code = '{DEFAULT_BUILDING_CODE}'"
    )
    op.alter_column(table, "building_id", nullable=False)
    op.create_foreign_key(
        f"fk_{table}_building_org",
        table,
        BUILDING_TABLE,
        ["organization_id", "building_id"],
        ["organization_id", "id"],
        ondelete="RESTRICT",
    )


def _create_default_building_triggers() -> None:
    op.execute(DEFAULT_BUILDING_FUNCTION_SQL)
    for table in BUILDING_TABLES:
        op.execute(
            f"CREATE TRIGGER trg_{table}_default_building "
            f"BEFORE INSERT ON public.{table} FOR EACH ROW "
            "EXECUTE FUNCTION app_security.trg_fn_default_building_id()"
        )


def _deduplicate_grid_versions() -> None:
    """Keep the newest duplicate and reject older ones before adding unique indexes."""
    op.execute(
        """
        WITH ranked AS (
            SELECT id,
                   row_number() OVER (
                       PARTITION BY organization_id, building_id, effective_date
                       ORDER BY id DESC
                   ) AS position
            FROM public.grid_version
            WHERE state = 'ACTIVE'
        )
        UPDATE public.grid_version AS version
        SET state = 'REJECTED'
        FROM ranked
        WHERE version.id = ranked.id AND ranked.position > 1
        """
    )
    op.execute(
        """
        WITH ranked AS (
            SELECT id,
                   row_number() OVER (
                       PARTITION BY organization_id, building_id
                       ORDER BY id DESC
                   ) AS position
            FROM public.grid_version
            WHERE state = 'PENDING'
        )
        UPDATE public.grid_version AS version
        SET state = 'REJECTED'
        FROM ranked
        WHERE version.id = ranked.id AND ranked.position > 1
        """
    )


def upgrade() -> None:
    _create_building_table()
    _seed_default_buildings()
    _create_day_table()
    for table in BUILDING_TABLES:
        _attach_default_building_to(table)
    op.add_column(
        "organization_grid_settings",
        sa.Column("travel_minutes", sa.Integer(), server_default=sa.text("30"), nullable=False),
    )
    op.create_check_constraint(TRAVEL_CHECK, "organization_grid_settings", "travel_minutes >= 0")
    _deduplicate_grid_versions()
    op.create_index(
        ACTIVE_INDEX,
        "grid_version",
        ["organization_id", "building_id", "effective_date"],
        unique=True,
        postgresql_where=sa.text("state = 'ACTIVE'"),
    )
    op.create_index(
        PENDING_INDEX,
        "grid_version",
        ["organization_id", "building_id"],
        unique=True,
        postgresql_where=sa.text("state = 'PENDING'"),
    )
    _create_default_building_triggers()


def downgrade() -> None:
    connection = op.get_bind()
    multi_building_org = connection.execute(
        sa.text(
            f"SELECT organization_id FROM public.{BUILDING_TABLE} "
            "GROUP BY organization_id HAVING count(*) > 1 LIMIT 1"
        )
    ).scalar()
    if multi_building_org is not None:
        raise RuntimeError(
            "Cannot downgrade 0018_school_buildings while an organization has more than one "
            "building."
        )

    for table in BUILDING_TABLES:
        op.execute(f"DROP TRIGGER trg_{table}_default_building ON public.{table}")
    op.execute("DROP FUNCTION app_security.trg_fn_default_building_id()")
    op.execute("DROP FUNCTION app_security.default_building_id(integer)")

    op.drop_index(ACTIVE_INDEX, table_name="grid_version")
    op.drop_index(PENDING_INDEX, table_name="grid_version")
    op.drop_constraint(TRAVEL_CHECK, "organization_grid_settings", type_="check")
    op.drop_column("organization_grid_settings", "travel_minutes")

    op.drop_table(DAY_TABLE)
    for table in BUILDING_TABLES:
        op.drop_constraint(f"fk_{table}_building_org", table, type_="foreignkey")
        op.drop_column(table, "building_id")
    op.drop_index("ix_school_building_organization_id", table_name=BUILDING_TABLE)
    op.drop_table(BUILDING_TABLE)
