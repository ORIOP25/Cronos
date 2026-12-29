"""Dashboard warning when the published schedule is near or past its last day.

F6-R54: 8 days before (none), 7 days before (EXPIRING), 0 days (EXPIRING) and 1 day
after (EXPIRED). F6-R62: the year published up to ``hard_end_date`` never warns.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app import models
from app.services import dashboard_service
from tests._support.scheduler_v1 import seed_v1_assignment

pytestmark = pytest.mark.postgresql


async def _seed(db_session, *, enabled: bool, published_until: date | None):
    seed = await seed_v1_assignment(db_session)
    settings = models.OrganizationSettings(
        organization_id=seed.organization.id,
        publish_by_periods_enabled=enabled,
    )
    db_session.add(settings)
    seed.state.published_until = published_until
    await db_session.commit()
    return seed, settings


async def _alerts(db_session, seed, settings, *, enabled, published_until, today):
    settings.publish_by_periods_enabled = enabled
    seed.state.published_until = published_until
    await db_session.commit()
    alerts, _, _, _ = await db_session.run_sync(
        lambda db: dashboard_service._get_overview(db, seed.organization.id, today)
    )
    return alerts


async def test_dashboard_publication_alerts_r54_last_week_and_after(db_session):
    last_day = date(2027, 3, 10)
    seed, settings = await _seed(db_session, enabled=True, published_until=last_day)
    cases = [
        (last_day - timedelta(days=8), None),
        (last_day - timedelta(days=7), "EXPIRING"),
        (last_day, "EXPIRING"),
        (last_day + timedelta(days=1), "EXPIRED"),
    ]
    for today, expected in cases:
        alerts = await _alerts(
            db_session,
            seed,
            settings,
            enabled=True,
            published_until=last_day,
            today=today,
        )
        assert alerts.publication_warning == expected, today
        assert alerts.published_until == last_day


async def test_dashboard_publication_alerts_r62_no_warning_when_year_is_fully_published(
    db_session,
):
    seed, settings = await _seed(db_session, enabled=True, published_until=None)
    hard_end = seed.year.hard_end_date
    for today in (
        hard_end - timedelta(days=3),
        hard_end,
        hard_end + timedelta(days=1),
    ):
        alerts = await _alerts(
            db_session,
            seed,
            settings,
            enabled=True,
            published_until=hard_end,
            today=today,
        )
        assert alerts.publication_warning is None, today


async def test_dashboard_publication_alerts_option_off_or_nothing_published(db_session):
    last_day = date(2027, 3, 10)
    seed, settings = await _seed(db_session, enabled=False, published_until=last_day)
    alerts = await _alerts(
        db_session,
        seed,
        settings,
        enabled=False,
        published_until=last_day,
        today=last_day,
    )
    assert alerts.publication_warning is None

    alerts = await _alerts(
        db_session,
        seed,
        settings,
        enabled=True,
        published_until=None,
        today=last_day,
    )
    assert alerts.publication_warning is None
    assert alerts.published_until is None
