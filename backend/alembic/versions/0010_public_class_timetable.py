"""Public class timetable: one secret read-only link per school.

``organization_settings`` gains the on/off switch and the secret token. The
public endpoints have no login, so ``resolve_public_timetable_organization``
(SECURITY DEFINER, like ``resolve_webhook_organization``) maps an enabled token
to its school before the tenant context exists. Deactivating a school also
turns its link off.

Revision ID: 0010_public_class_timetable
Revises: 0009_lesson_approval
"""

import sqlalchemy as sa

from alembic import op

revision = "0010_public_class_timetable"
down_revision = "0009_lesson_approval"
branch_labels = None
depends_on = None

TOKEN_CONSTRAINT = "organization_settings_public_timetable_token_key"

# Column grants keep the definer role to what the two functions read and write.
DEFINER_GRANTS_SQL = """
GRANT SELECT (organization_id, public_timetable_enabled, public_timetable_token),
      UPDATE (public_timetable_enabled)
    ON TABLE public.organization_settings TO cronos_auth_definer;
"""

RESOLVE_FUNCTION_SQL = """
CREATE FUNCTION app_security.resolve_public_timetable_organization(requested_token text)
    RETURNS integer
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
      SELECT organization_id FROM public.organization_settings
      WHERE public_timetable_token = requested_token AND public_timetable_enabled
      LIMIT 1
    $$;
ALTER FUNCTION app_security.resolve_public_timetable_organization(requested_token text)
    OWNER TO cronos_auth_definer;
REVOKE ALL ON FUNCTION app_security.resolve_public_timetable_organization(requested_token text)
    FROM PUBLIC;
GRANT ALL ON FUNCTION app_security.resolve_public_timetable_organization(requested_token text)
    TO cronos_app;
"""

DEACTIVATE_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION app_security.deactivate_organization(requested_clerk_org_id text)
    RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
DECLARE v_organization_id integer;
BEGIN
  UPDATE public.organization SET plan_status = 'inactive'
  WHERE clerk_org_id = requested_clerk_org_id RETURNING id INTO v_organization_id;
  IF v_organization_id IS NULL THEN RETURN FALSE; END IF;
  UPDATE public.organization_membership
  SET lifecycle_status = 'archived', access_status = 'none', updated_at = CURRENT_TIMESTAMP
  WHERE organization_id = v_organization_id;
{public_timetable_off}  RETURN TRUE;
END
$$;
"""

PUBLIC_TIMETABLE_OFF_SQL = """  UPDATE public.organization_settings SET public_timetable_enabled = false
  WHERE organization_id = v_organization_id;
"""


def upgrade() -> None:
    op.add_column(
        "organization_settings",
        sa.Column(
            "public_timetable_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "organization_settings",
        sa.Column("public_timetable_token", sa.String(length=32), nullable=True),
    )
    op.create_unique_constraint(
        TOKEN_CONSTRAINT, "organization_settings", ["public_timetable_token"]
    )
    op.execute(DEFINER_GRANTS_SQL)
    op.execute(RESOLVE_FUNCTION_SQL)
    op.execute(DEACTIVATE_FUNCTION_SQL.format(public_timetable_off=PUBLIC_TIMETABLE_OFF_SQL))


def downgrade() -> None:
    op.execute(DEACTIVATE_FUNCTION_SQL.format(public_timetable_off=""))
    op.execute(
        "DROP FUNCTION app_security.resolve_public_timetable_organization(requested_token text)"
    )
    op.execute(
        "REVOKE ALL (organization_id, public_timetable_enabled, public_timetable_token) "
        "ON TABLE public.organization_settings FROM cronos_auth_definer"
    )
    op.drop_constraint(TOKEN_CONSTRAINT, "organization_settings", type_="unique")
    op.drop_column("organization_settings", "public_timetable_token")
    op.drop_column("organization_settings", "public_timetable_enabled")
