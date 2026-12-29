"""Founder bootstrap names the person, not the school.

``app_security.bootstrap_organization_admin`` wrote the school name into the
founder membership's display name. It now writes the person's profile name,
falling back to the email. Existing memberships whose display name is still
the school name and whose account has another name are corrected in place.
The data correction is not reversed on downgrade; the old function definition
is restored.

Revision ID: 0029_bootstrap_display_name
Revises: 0028_free_rooms_link
"""

from alembic import op

revision = "0029_bootstrap_display_name"
down_revision = "0028_free_rooms_link"
branch_labels = None
depends_on = None

FUNCTION_SIGNATURE = (
    "app_security.bootstrap_organization_admin("
    "requested_clerk_user_id text, requested_clerk_org_id text, "
    "requested_organization_name text, requested_email text, "
    "requested_profile_name text, requested_membership_id text)"
)

PROFILE_NAME_EXPRESSION = "left(coalesce(nullif(trim(requested_profile_name), ''), v_email), 150)"
ORGANIZATION_NAME_EXPRESSION = "requested_organization_name"

FUNCTION_SQL = f"""
CREATE OR REPLACE FUNCTION {FUNCTION_SIGNATURE}
    RETURNS TABLE(account_id integer, organization_id integer, membership_id integer)
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'public'
    AS $$
        DECLARE
            v_org integer;
            v_account integer;
            v_member integer;
            v_email text := lower(coalesce(nullif(trim(requested_email), ''), requested_clerk_user_id || '@clerk.local'));
        BEGIN
            PERFORM pg_advisory_xact_lock(hashtext(requested_clerk_org_id));
            SELECT id INTO v_org FROM public.organization WHERE clerk_org_id = requested_clerk_org_id;
            IF v_org IS NULL THEN
                INSERT INTO public.organization(name, clerk_org_id, plan_status, foundation_status)
                VALUES (requested_organization_name, requested_clerk_org_id, 'active', 'NOT_STARTED')
                RETURNING id INTO v_org;
            ELSIF (SELECT plan_status FROM public.organization WHERE id = v_org) <> 'active' THEN
                RETURN;
            END IF;
            IF EXISTS (SELECT 1 FROM public.organization_membership m WHERE m.organization_id = v_org) THEN
                RETURN QUERY SELECT u.id, v_org, m.id FROM public."user" u
                JOIN public.organization_membership m ON m.account_id = u.id
                WHERE m.organization_id = v_org AND u.clerk_user_id = requested_clerk_user_id
                  AND m.clerk_membership_id = requested_membership_id AND m.lifecycle_status = 'active'
                  AND m.access_status = 'active' AND m.can_admin;
                RETURN;
            END IF;
            SELECT id INTO v_account FROM public."user" WHERE clerk_user_id = requested_clerk_user_id;
            IF v_account IS NULL THEN
                SELECT id INTO v_account FROM public."user" WHERE lower(email) = v_email AND clerk_user_id IS NULL;
            END IF;
            IF v_account IS NULL AND EXISTS (SELECT 1 FROM public."user" WHERE lower(email) = v_email) THEN
                RETURN;
            END IF;
            IF v_account IS NULL THEN
                INSERT INTO public."user"(name, email, clerk_user_id, clerk_profile_name, last_clerk_sync_at, created_at, updated_at)
                VALUES (requested_profile_name, v_email, requested_clerk_user_id, requested_profile_name, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                RETURNING id INTO v_account;
            END IF;
            INSERT INTO public.organization_membership(
                organization_id, account_id, organization_display_name, lifecycle_status, access_status,
                can_admin, can_teach, clerk_membership_id, created_by_membership_id,
                updated_by_membership_id, lock_version, created_at, updated_at
            ) VALUES (
                v_org, v_account, {{display_name}}, 'active', 'active', true, false,
                requested_membership_id, NULL, NULL, 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
            ) RETURNING id INTO v_member;
            UPDATE public.organization_membership
            SET created_by_membership_id = v_member,
                updated_by_membership_id = v_member
            WHERE id = v_member;
            RETURN QUERY SELECT v_account, v_org, v_member;
        END;
        $$;
"""

FUNCTION_PRIVILEGES_SQL = f"""
ALTER FUNCTION {FUNCTION_SIGNATURE} OWNER TO cronos_auth_definer;
REVOKE ALL ON FUNCTION {FUNCTION_SIGNATURE} FROM PUBLIC;
GRANT ALL ON FUNCTION {FUNCTION_SIGNATURE} TO cronos_app;
"""

CORRECT_EXISTING_NAMES_SQL = """
UPDATE public.organization_membership AS m
SET organization_display_name = coalesce(
        nullif(trim(u.clerk_profile_name), ''),
        nullif(trim(u.name), '')
    )
FROM public.organization AS o, public."user" AS u
WHERE o.id = m.organization_id
  AND u.id = m.account_id
  AND m.organization_display_name = o.name
  AND coalesce(nullif(trim(u.clerk_profile_name), ''), nullif(trim(u.name), '')) IS NOT NULL
  AND coalesce(nullif(trim(u.clerk_profile_name), ''), nullif(trim(u.name), '')) <> o.name
  AND char_length(coalesce(nullif(trim(u.clerk_profile_name), ''), nullif(trim(u.name), ''))) <= 150;
"""


def upgrade() -> None:
    op.execute(FUNCTION_SQL.format(display_name=PROFILE_NAME_EXPRESSION))
    op.execute(FUNCTION_PRIVILEGES_SQL)
    op.execute(CORRECT_EXISTING_NAMES_SQL)


def downgrade() -> None:
    op.execute(FUNCTION_SQL.format(display_name=ORGANIZATION_NAME_EXPRESSION))
    op.execute(FUNCTION_PRIVILEGES_SQL)
