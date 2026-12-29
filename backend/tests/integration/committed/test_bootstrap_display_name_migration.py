"""Contract for migration 0029_bootstrap_display_name (W01, F6-R19, F6-R20).

The founder bootstrap must name the membership with the person's profile
name, not with the school name. The migration also fixes existing membership
rows whose display name is the school name and whose account has another
name.
"""

import pytest
from sqlalchemy import text

from alembic import command
from scripts import audit_database_integrity, audit_triggers
from tests._support.db_fixtures import _alembic_config, sync_test_engine, test_engine

pytestmark = pytest.mark.postgresql

PREVIOUS_REVISION = "0028_free_rooms_link"
BOOTSTRAP_SQL = """
    SELECT account_id, organization_id, membership_id
    FROM app_security.bootstrap_organization_admin(
        :user_id, :org_id, :org_name, :email, :profile, :membership_id
    )
"""


def _bootstrap(connection, *, marker: str, org_name: str, profile: str | None):
    return connection.execute(
        text(BOOTSTRAP_SQL),
        {
            "user_id": f"user-{marker}",
            "org_id": f"org-{marker}",
            "org_name": org_name,
            "email": f"{marker}@example.test",
            "profile": profile,
            "membership_id": f"membership-{marker}",
        },
    ).one()


def _display_name(connection, membership_id: int) -> str:
    return connection.scalar(
        text("SELECT organization_display_name FROM organization_membership WHERE id = :id"),
        {"id": membership_id},
    )


def _insert_membership(
    connection,
    *,
    school_id: int,
    marker: str,
    account_name: str | None,
    clerk_profile_name: str | None,
    display_name: str,
) -> int:
    account_id = connection.execute(
        text(
            'INSERT INTO public."user"('
            "name, email, clerk_user_id, clerk_profile_name, created_at, updated_at"
            ") VALUES (:name, :email, :clerk_user_id, :clerk_profile_name, "
            "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) RETURNING id"
        ),
        {
            "name": account_name,
            "email": f"{marker}@example.test",
            "clerk_user_id": f"user-{marker}",
            "clerk_profile_name": clerk_profile_name,
        },
    ).scalar_one()
    return connection.execute(
        text(
            "INSERT INTO public.organization_membership("
            "organization_id, account_id, organization_display_name, lifecycle_status, "
            "access_status, can_admin, can_teach, lock_version, created_at, updated_at"
            ") VALUES (:school_id, :account_id, :display_name, 'active', 'active', "
            "true, false, 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) RETURNING id"
        ),
        {
            "school_id": school_id,
            "account_id": account_id,
            "display_name": display_name,
        },
    ).scalar_one()


def test_upgrade_fixes_only_memberships_showing_the_school_name(clean_database):
    config = _alembic_config()
    try:
        command.downgrade(config, PREVIOUS_REVISION)
        with sync_test_engine.begin() as connection:
            school_id = connection.execute(
                text(
                    "INSERT INTO public.organization(name, clerk_org_id, plan_status) "
                    "VALUES ('Escola Exemplo', 'org-exemplo', 'active') RETURNING id"
                )
            ).scalar_one()
            rows = {
                "profile": _insert_membership(
                    connection,
                    school_id=school_id,
                    marker="profile",
                    account_name="Outro Nome",
                    clerk_profile_name="  Ana Exemplo  ",
                    display_name="Escola Exemplo",
                ),
                "fallback": _insert_membership(
                    connection,
                    school_id=school_id,
                    marker="fallback",
                    account_name="Beto Exemplo",
                    clerk_profile_name=None,
                    display_name="Escola Exemplo",
                ),
                "no_name": _insert_membership(
                    connection,
                    school_id=school_id,
                    marker="no-name",
                    account_name=None,
                    clerk_profile_name=None,
                    display_name="Escola Exemplo",
                ),
                "school_name_only": _insert_membership(
                    connection,
                    school_id=school_id,
                    marker="school-name",
                    account_name="Escola Exemplo",
                    clerk_profile_name="",
                    display_name="Escola Exemplo",
                ),
                "handwritten": _insert_membership(
                    connection,
                    school_id=school_id,
                    marker="handwritten",
                    account_name="Outro Nome",
                    clerk_profile_name="Carla Exemplo",
                    display_name="Nome Escrito à Mão",
                ),
                "too_long": _insert_membership(
                    connection,
                    school_id=school_id,
                    marker="too-long",
                    account_name="Outro Nome",
                    clerk_profile_name="A" * 200,
                    display_name="Escola Exemplo",
                ),
            }

        command.upgrade(config, "head")

        with sync_test_engine.connect() as connection:
            names = {
                key: _display_name(connection, membership_id) for key, membership_id in rows.items()
            }
        assert names == {
            "profile": "Ana Exemplo",
            "fallback": "Beto Exemplo",
            "no_name": "Escola Exemplo",
            "school_name_only": "Escola Exemplo",
            "handwritten": "Nome Escrito à Mão",
            "too_long": "Escola Exemplo",
        }
        command.check(config)
    finally:
        command.upgrade(config, "head")


def test_function_uses_the_profile_name_and_downgrade_restores_the_old_definition(
    clean_database,
):
    config = _alembic_config()
    try:
        command.downgrade(config, PREVIOUS_REVISION)
        with sync_test_engine.begin() as connection:
            _, _, old_id = _bootstrap(
                connection,
                marker="before",
                org_name="Escola Antiga",
                profile="Ana Exemplo",
            )
            assert _display_name(connection, old_id) == "Escola Antiga"

        command.upgrade(config, "head")

        with sync_test_engine.begin() as connection:
            assert _display_name(connection, old_id) == "Ana Exemplo"
            _, _, new_id = _bootstrap(
                connection,
                marker="after",
                org_name="Escola Nova",
                profile="Beto Exemplo",
            )
            assert _display_name(connection, new_id) == "Beto Exemplo"
            _, _, null_id = _bootstrap(
                connection,
                marker="null-profile",
                org_name="Escola Sem Nome",
                profile=None,
            )
            assert _display_name(connection, null_id) == "null-profile@example.test"
            _, _, blank_id = _bootstrap(
                connection,
                marker="blank-profile",
                org_name="Escola Nome Vazio",
                profile="   ",
            )
            assert _display_name(connection, blank_id) == "blank-profile@example.test"
            function = connection.execute(
                text(
                    """
                    SELECT pg_get_userbyid(p.proowner),
                           p.prosecdef,
                           EXISTS (
                               SELECT 1 FROM aclexplode(p.proacl) a
                               WHERE a.grantee = 'cronos_app'::regrole
                                 AND a.privilege_type = 'EXECUTE'
                           ),
                           EXISTS (
                               SELECT 1 FROM aclexplode(p.proacl) a
                               WHERE a.grantee = 0
                                 AND a.privilege_type = 'EXECUTE'
                           )
                    FROM pg_proc p
                    JOIN pg_namespace n ON n.oid = p.pronamespace
                    WHERE n.nspname = 'app_security'
                      AND p.proname = 'bootstrap_organization_admin'
                    """
                )
            ).one()
            assert tuple(function) == ("cronos_auth_definer", True, True, False)

        command.downgrade(config, PREVIOUS_REVISION)

        with sync_test_engine.begin() as connection:
            _, _, down_id = _bootstrap(
                connection,
                marker="down",
                org_name="Escola Final",
                profile="Carla Exemplo",
            )
            assert _display_name(connection, down_id) == "Escola Final"
    finally:
        command.upgrade(config, "head")


def test_integrity_audit_accepts_the_migrated_test_database(clean_database):
    with sync_test_engine.connect() as connection:
        assert audit_database_integrity._audit_connection(connection) == []


async def test_trigger_audit_accepts_the_migrated_test_database(clean_database, monkeypatch):
    monkeypatch.setattr(audit_triggers, "engine_async", test_engine)
    assert await audit_triggers._check_triggers() == []
