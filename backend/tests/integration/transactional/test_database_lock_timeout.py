"""A test that forgets to commit must fail with an error, never hang."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests._support.db_fixtures import RuntimeTestingSessionLocal, TestingSessionLocal

pytestmark = [pytest.mark.asyncio, pytest.mark.postgresql]

LOCK = text("SELECT pg_advisory_xact_lock(734211)")


async def test_every_test_session_stops_waiting_for_a_lock(db_session, runtime_db_session):
    for session in (db_session, runtime_db_session):
        assert await session.scalar(text("SHOW lock_timeout")) == "15s"


async def test_a_session_blocked_by_an_open_transaction_raises(clean_database):
    async with TestingSessionLocal() as holder, RuntimeTestingSessionLocal() as blocked:
        await holder.execute(LOCK)
        await blocked.execute(text("SET LOCAL lock_timeout = '200ms'"))
        with pytest.raises(DBAPIError, match="lock timeout"):
            await blocked.execute(LOCK)
