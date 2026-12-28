"""Free rooms: one secret read-only link per school.

``organization_settings`` gains the on/off switch and the secret token. The
public endpoint has no login, so ``resolve_free_rooms_organization``
(SECURITY DEFINER, like ``resolve_public_timetable_organization``) maps an
enabled token to its school before the tenant context exists. Deactivating a
school also turns both public links off.

Revision ID: 0028_free_rooms_link
Revises: 0027_manual_lesson_edits
"""

import sqlalchemy as sa

from alembic import op

revision = "0028_free_rooms_link"
down_revision = "0027_manual_lesson_edits"
branch_labels = None
depends_on = None

TOKEN_CONSTRAINT = "organization_settings_free_rooms_token_key"

# Column grants keep the definer role to what the two functions read and write.
DEFINER_GRANTS_SQL = """
GRANT SELECT (free_rooms_enabled, free_rooms_token),
      UPDATE (free_rooms_enabled)
    ON TABLE public.organization_settings TO cronos_auth_definer;
"""

RESOLVE_FUNCTION_SQL = """
CREATE FUNCTION app_security.resolve_free_rooms_organization(requested_token text)
    RETURNS integer
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
      SELECT organization_id FROM public.organization_settings
      WHERE free_rooms_token = requested_token AND free_rooms_enabled
      LIMIT 1
    $$;
ALTER FUNCTION app_security.resolve_free_rooms_organization(requested_token text)
    OWNER TO cronos_auth_definer;
REVOKE ALL ON FUNCTION app_security.resolve_free_rooms_organization(requested_token text)
    FROM PUBLIC;
GRANT ALL ON FUNCTION app_security.resolve_free_rooms_organization(requested_token text)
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
{links_off}  RETURN TRUE;
END
$$;
"""

BOTH_LINKS_OFF_SQL = """  UPDATE public.organization_settings
  SET public_timetable_enabled = false, free_rooms_enabled = false
  WHERE organization_id = v_organization_id;
"""

PUBLIC_TIMETABLE_OFF_SQL = """  UPDATE public.organization_settings SET public_timetable_enabled = false
  WHERE organization_id = v_organization_id;
"""


def upgrade() -> None:
    op.add_column(
        "organization_settings",
        sa.Column(
            "free_rooms_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "organization_settings",
        sa.Column("free_rooms_token", sa.String(length=32), nullable=True),
    )
    op.create_unique_constraint(
        TOKEN_CONSTRAINT, "organization_settings", ["free_rooms_token"]
    )
    op.execute(DEFINER_GRANTS_SQL)
    op.execute(RESOLVE_FUNCTION_SQL)
    op.execute(DEACTIVATE_FUNCTION_SQL.format(links_off=BOTH_LINKS_OFF_SQL))


def downgrade() -> None:
    op.execute(DEACTIVATE_FUNCTION_SQL.format(links_off=PUBLIC_TIMETABLE_OFF_SQL))
    op.execute(
        "DROP FUNCTION app_security.resolve_free_rooms_organization(requested_token text)"
    )
    op.execute(
        "REVOKE ALL (free_rooms_enabled, free_rooms_token) "
        "ON TABLE public.organization_settings FROM cronos_auth_definer"
    )
    op.drop_constraint(TOKEN_CONSTRAINT, "organization_settings", type_="unique")
    op.drop_column("organization_settings", "free_rooms_token")
    op.drop_column("organization_settings", "free_rooms_enabled")
