from datetime import date

from app.services.schedule_service import teacher_week_horizon

START = date(2026, 9, 16)  # Wednesday
HARD_END = date(2027, 6, 18)  # Friday


def test_horizon_needs_a_coherent_hard_end_date():
    assert teacher_week_horizon(START, None, date(2026, 10, 7)) is None
    assert teacher_week_horizon(date(2027, 7, 1), HARD_END, date(2026, 10, 7)) is None


def test_horizon_spans_the_mondays_of_the_school_year():
    horizon = teacher_week_horizon(START, HARD_END, date(2026, 10, 8))

    assert horizon == {
        "min_week_start": date(2026, 9, 14),
        "week_start_recommended": date(2026, 10, 5),
        "hard_end_date": HARD_END,
    }


def test_recommended_week_stays_inside_the_school_year():
    before = teacher_week_horizon(START, HARD_END, date(2026, 8, 1))
    after = teacher_week_horizon(START, HARD_END, date(2027, 8, 1))

    assert before["week_start_recommended"] == date(2026, 9, 14)
    assert after["week_start_recommended"] == date(2027, 6, 14)


def test_missing_start_date_falls_back_to_the_hard_end_week():
    horizon = teacher_week_horizon(None, HARD_END, date(2026, 10, 8))

    assert horizon["min_week_start"] == date(2027, 6, 14)
    assert horizon["week_start_recommended"] == date(2027, 6, 14)
