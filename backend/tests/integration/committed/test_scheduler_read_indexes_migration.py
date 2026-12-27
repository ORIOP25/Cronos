"""Contract for migration 0026_scheduler_read_indexes (A5).

The scheduler read paths need two composite indexes. The upgrade creates them,
the downgrade removes them, and the model metadata matches the schema.
"""

import pytest
from sqlalchemy import text

from alembic import command
from tests._support.db_fixtures import _alembic_config, sync_test_engine

pytestmark = pytest.mark.postgresql

PREVIOUS_REVISION = "0025_drop_constraint"
INDEXES = (
    (
        "ix_scheduler_lesson_v1_version_date",
        "scheduler_lesson_v1",
        "(organization_id, school_year_id, version_id, school_date)",
    ),
    (
        "ix_scheduler_lesson_log_v1_year_status_withdrawn",
        "scheduler_lesson_log_v1",
        "(organization_id, school_year_id, status, withdrawn_at)",
    ),
)


def _index_rows(connection) -> dict[str, tuple[str, str]]:
    rows = connection.execute(
        text(
            """
            SELECT indexname, tablename, indexdef
            FROM pg_indexes
            WHERE schemaname = 'public'
              AND indexname = ANY(:names)
            """
        ),
        {"names": [name for name, _table, _columns in INDEXES]},
    ).all()
    return {name: (table, indexdef) for name, table, indexdef in rows}


def test_migration_0026_creates_and_drops_scheduler_read_indexes(clean_database):
    config = _alembic_config()
    command.downgrade(config, PREVIOUS_REVISION)
    try:
        with sync_test_engine.connect() as connection:
            assert _index_rows(connection) == {}
        command.upgrade(config, "head")
        with sync_test_engine.connect() as connection:
            found = _index_rows(connection)
        assert set(found) == {name for name, _table, _columns in INDEXES}
        for name, table, columns in INDEXES:
            found_table, definition = found[name]
            assert found_table == table
            assert columns in definition
        command.check(config)
    finally:
        command.upgrade(config, "head")
