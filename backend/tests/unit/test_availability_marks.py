"""Pure rule of the school availability marks (W05)."""

from datetime import date

import pytest

from app.scheduler.domain.availability_marks import (
    ADDITIONAL_SCORE,
    LESSONS_SCORE,
    ROLES_SCORE,
    AvailabilityMark,
    alternation_week,
    mark_at,
)


def test_score_constants_follow_the_schema():
    assert (LESSONS_SCORE, ADDITIONAL_SCORE, ROLES_SCORE) == (2, 0, 3)


@pytest.mark.parametrize(
    ("submitted", "score", "expected"),
    [
        (False, None, AvailabilityMark.FREE),
        (False, 2, AvailabilityMark.FREE),
        (False, 0, AvailabilityMark.FREE),
        (False, 3, AvailabilityMark.FREE),
        (True, None, AvailabilityMark.BLANK),
        (True, 2, AvailabilityMark.AULAS),
        (True, 0, AvailabilityMark.ADICIONAIS),
        (True, 3, AvailabilityMark.CARGOS),
    ],
)
def test_mark_at_covers_every_combination(submitted, score, expected):
    assert mark_at(submitted, score) is expected


@pytest.mark.parametrize("score", [-1, 1, 4])
def test_mark_at_rejects_scores_that_are_no_longer_stored(score):
    with pytest.raises(ValueError, match="score"):
        mark_at(True, score)


def test_alternation_week_without_start_is_always_week_one():
    assert alternation_week(date(2027, 3, 3), None) == 1


def test_alternation_week_counts_monday_to_monday():
    start = date(2027, 1, 4)  # Monday
    assert alternation_week(date(2027, 1, 4), start) == 1
    assert alternation_week(date(2027, 1, 8), start) == 1  # Friday of the same week
    assert alternation_week(date(2027, 1, 11), start) == 2
    assert alternation_week(date(2027, 1, 17), start) == 2  # Sunday
    assert alternation_week(date(2027, 1, 18), start) == 1


def test_alternation_week_start_on_a_wednesday_counts_by_its_monday():
    start = date(2027, 1, 6)  # Wednesday of the week of 4 Jan
    assert alternation_week(date(2027, 1, 4), start) == 1
    assert alternation_week(date(2027, 1, 11), start) == 2


def test_alternation_week_crosses_the_year_boundary():
    start = date(2026, 12, 21)  # Monday
    assert alternation_week(date(2026, 12, 28), start) == 2
    assert alternation_week(date(2027, 1, 4), start) == 1
    assert alternation_week(date(2027, 1, 11), start) == 2


def test_alternation_week_never_stops_over_a_holiday_gap():
    start = date(2026, 12, 14)  # Monday, then four weeks of Christmas break
    assert alternation_week(date(2027, 1, 11), start) == 1  # 4 weeks later
    assert alternation_week(date(2027, 1, 18), start) == 2
