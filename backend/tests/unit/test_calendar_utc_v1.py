"""The offset rule of ``_unambiguous_utc`` matches the two-fold reference algorithm."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.scheduler.domain.calendar import _unambiguous_utc

ZONES = (
    "Europe/Lisbon",
    "Atlantic/Azores",
    "America/New_York",
    "Australia/Lord_Howe",
)
ORDINARY_WEEK = (date(2026, 6, 15), date(2026, 6, 21))


def _reference(day: date, local_time: time, zone: ZoneInfo) -> datetime:
    local = datetime.combine(day, local_time)
    candidates = set()
    for fold in (0, 1):
        instant = local.replace(tzinfo=zone, fold=fold).astimezone(UTC)
        if instant.astimezone(zone).replace(tzinfo=None) == local:
            candidates.add(instant)
    if len(candidates) != 1:
        raise ValueError("Local time is ambiguous or does not exist in the school timezone.")
    return candidates.pop()


def _clock_change_days(zone: ZoneInfo, year: int) -> tuple[date, ...]:
    day = date(year, 1, 1)
    last = date(year, 12, 31)
    changes: list[date] = []
    previous = datetime.combine(day, time(12), tzinfo=zone).utcoffset()
    while day < last:
        day += timedelta(days=1)
        offset = datetime.combine(day, time(12), tzinfo=zone).utcoffset()
        if offset != previous:
            changes.append(day)
        previous = offset
    return tuple(changes)


def _outcome(function, day: date, local_time: time, zone: ZoneInfo):
    try:
        result = function(day, local_time, zone)
    except ValueError as exc:
        return ("error", str(exc))
    return ("ok", result, result.fold, result.tzinfo)


def _days_around_changes(zone: ZoneInfo) -> tuple[date, ...]:
    changes = [
        day for year in (2026, 2027) for day in _clock_change_days(zone, year)
    ]
    days = {
        change + timedelta(days=offset) for change in changes for offset in (-1, 0, 1)
    }
    first, last = ORDINARY_WEEK
    days.update(first + timedelta(days=offset) for offset in range((last - first).days + 1))
    return tuple(sorted(days))


@pytest.mark.parametrize("zone_name", ZONES)
def test_offset_rule_matches_reference_on_clock_changes_and_ordinary_week(zone_name):
    zone = ZoneInfo(zone_name)
    days = _days_around_changes(zone)
    assert days
    for day in days:
        for minutes in range(0, 24 * 60, 15):
            local_time = time(minutes // 60, minutes % 60)
            assert _outcome(_unambiguous_utc, day, local_time, zone) == _outcome(
                _reference, day, local_time, zone
            ), f"{zone_name} {day} {local_time}"


@pytest.mark.parametrize(
    ("day", "local_time"),
    [
        (date(2027, 3, 28), time(1, 30)),  # Lisbon gap
        (date(2026, 10, 25), time(1, 30)),  # Lisbon overlap
    ],
)
def test_lisbon_gap_and_overlap_raise(day, local_time):
    zone = ZoneInfo("Europe/Lisbon")
    with pytest.raises(ValueError, match="ambiguous or does not exist"):
        _unambiguous_utc(day, local_time, zone)
