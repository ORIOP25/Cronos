"""Phase 3 S2: school availability marks, alternation and teacher lunch in the engine.

The pure readers are exercised without a database: ``_preference_unavailability``
turns marks into hard and soft unavailability (W06, W07) and
``teacher_lunch_blocks`` turns a teacher's lunch choice into a forbidden interval
and a school-window exemption (W08).
"""

from datetime import date, time, timedelta

from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    CandidateSchedule,
    GridSlot,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import (
    VALIDATOR_VERSION,
    ValidationViolationCode,
    validate_candidate,
)
from app.scheduler.domain.teacher_presence import teacher_lunch_blocks
from app.scheduler.infrastructure.snapshot import _preference_unavailability
from tests.unit.test_scheduler_lunch_break_v1 import (
    LUNCH,
    MONDAY,
    TZ,
    _lessons,
)
from tests.unit.test_scheduler_lunch_break_v1 import _period as lunch_period
from tests.unit.test_scheduler_lunch_break_v1 import (
    _snapshot as lunch_snapshot,
)
from tests.unit.test_scheduler_snapshot_preferences_v1 import SIGNATURES, _calendar
from tests.unit.test_scheduler_w04_w05_regressions_v1 import period

AULAS, ADICIONAIS, CARGOS = 2, 0, 3
TEACHER = UnavailableResource.TEACHER
FIRST_WEEK, SECOND_WEEK = 1, 2


def _rows(*cells):
    """(timeslot_id, score) pairs of resource 1 in week 1."""
    return [(1, timeslot_id, score, FIRST_WEEK) for timeslot_id, score in cells]


def test_f3_r09_a_teacher_without_proposal_is_eligible_at_every_hour():
    calendar = _calendar((period(0), period(1), period(2)), SIGNATURES)

    hard, soft = _preference_unavailability(TEACHER, [], calendar, submitted={})

    assert hard == []
    assert soft == []


def test_f3_r09_rows_of_a_teacher_that_did_not_submit_are_ignored():
    calendar = _calendar((period(0), period(1)), SIGNATURES)

    hard, soft = _preference_unavailability(TEACHER, _rows((10, AULAS)), calendar, submitted={})

    assert (hard, soft) == ([], [])


def test_f3_r10_a_submitted_teacher_is_ineligible_where_the_cell_is_blank():
    periods = (period(0), period(1), period(2))
    calendar = _calendar(periods, SIGNATURES)

    hard, soft = _preference_unavailability(
        TEACHER, _rows((10, AULAS)), calendar, submitted={1: None}
    )

    assert {row.period for row in hard} == {periods[1], periods[2]}
    assert all(row.resource_type is TEACHER and row.resource_id == 1 for row in hard)
    assert soft == []


def test_a_submitted_resource_without_any_row_is_blank_everywhere():
    periods = (period(0), period(1))
    calendar = _calendar(periods, SIGNATURES)

    hard, soft = _preference_unavailability(
        UnavailableResource.CLASS, [], calendar, submitted={7: None}
    )

    assert {row.period for row in hard} == set(periods)
    assert soft == []


def test_adicionais_and_cargos_are_soft_and_aulas_weighs_nothing():
    periods = (period(0), period(1), period(2))
    calendar = _calendar(periods, SIGNATURES)

    hard, soft = _preference_unavailability(
        TEACHER,
        _rows((10, AULAS), (11, ADICIONAIS), (12, CARGOS)),
        calendar,
        submitted={1: None},
    )

    assert hard == []
    assert {row.period for row in soft} == {periods[1], periods[2]}


def test_extra_preferred_still_softens_a_teacher_that_did_not_submit():
    periods = (period(0), period(1), period(2))
    calendar = _calendar(periods, SIGNATURES)

    hard, soft = _preference_unavailability(
        TEACHER, [], calendar, submitted={}, extra_preferred=[(1, 10)]
    )

    assert hard == []
    assert {row.period for row in soft} == {periods[1], periods[2]}


def test_extra_preferred_adds_to_the_aulas_coverage_of_a_submitted_teacher():
    periods = (period(0), period(1), period(2))
    calendar = _calendar(periods, SIGNATURES)

    hard, soft = _preference_unavailability(
        TEACHER,
        _rows((10, AULAS), (11, AULAS), (12, ADICIONAIS)),
        calendar,
        submitted={1: None},
        extra_preferred=[(1, 11)],
    )

    assert hard == []
    assert {row.period for row in soft} == {periods[2]}


# --- Alternation (W07): Mondays from 4 January 2027, Easter week 29 March off ---

ALTERNATION_START = date(2027, 1, 4)
EASTER_MONDAY = date(2027, 3, 29)
MONDAY_9_10 = (0, time(9), time(10))


def _mondays(first, count):
    return tuple(
        monday
        for monday in (first + timedelta(weeks=index) for index in range(count))
        if monday != EASTER_MONDAY
    )


def _monday_periods(mondays):
    return tuple(normalize_period(day, time(9), time(10), TZ) for day in mondays)


def _alternating_hard_dates(mondays):
    calendar = _calendar(_monday_periods(mondays), {10: MONDAY_9_10})
    hard, soft = _preference_unavailability(
        TEACHER,
        [(1, 10, AULAS, FIRST_WEEK)],
        calendar,
        submitted={1: ALTERNATION_START},
    )
    assert soft == []
    return {row.period.school_date for row in hard}


def test_f3_r11_week_two_without_a_row_leaves_lessons_on_alternate_mondays():
    mondays = _mondays(ALTERNATION_START, 14)

    blocked = _alternating_hard_dates(mondays)

    allowed = [day for day in mondays if day not in blocked]
    assert allowed[:3] == [date(2027, 1, 4), date(2027, 1, 18), date(2027, 2, 1)]
    # The weeks keep counting through the Easter gap: 5 April is week 2 and 12 April week 1.
    assert date(2027, 4, 5) in blocked
    assert date(2027, 4, 12) not in blocked
    assert all(((day - ALTERNATION_START).days // 7) % 2 == 0 for day in allowed)


def test_f3_r12_generating_from_another_start_date_gives_the_same_mondays():
    full = _mondays(ALTERNATION_START, 14)
    later = tuple(day for day in full if day >= date(2027, 2, 15))

    blocked_full = _alternating_hard_dates(full)
    blocked_later = _alternating_hard_dates(later)

    assert blocked_later == {day for day in blocked_full if day >= date(2027, 2, 15)}


def test_the_week_two_row_is_used_on_week_two_dates():
    mondays = _mondays(ALTERNATION_START, 4)
    calendar = _calendar(_monday_periods(mondays), {10: MONDAY_9_10})

    hard, _ = _preference_unavailability(
        TEACHER,
        [(1, 10, AULAS, SECOND_WEEK)],
        calendar,
        submitted={1: ALTERNATION_START},
    )

    assert {row.period.school_date for row in hard} == {mondays[0], mondays[2]}


def test_without_an_alternation_start_week_one_applies_every_week():
    mondays = _mondays(ALTERNATION_START, 4)
    calendar = _calendar(_monday_periods(mondays), {10: MONDAY_9_10})

    hard, _ = _preference_unavailability(
        TEACHER,
        [(1, 10, AULAS, FIRST_WEEK), (1, 10, ADICIONAIS, SECOND_WEEK)],
        calendar,
        submitted={1: None},
    )

    assert hard == []


# --- Teacher lunch (W08) ---

TUESDAY_1330 = (1, FIRST_WEEK, time(13, 30))


def _lunch_blocks(preferences, *, rule=LUNCH, starts=None):
    dates = [date(2026, 9, 21) + timedelta(days=offset) for offset in range(14)]
    return teacher_lunch_blocks([(5, *row) for row in preferences], starts or {}, dates, rule, TZ)


def test_f3_r28_the_teacher_lunch_forbids_its_interval_on_that_weekday_only():
    blocks, days = _lunch_blocks([TUESDAY_1330])

    tuesdays = {date(2026, 9, 22), date(2026, 9, 29)}
    assert {row.period.school_date for row in blocks} == tuesdays
    assert {(row.period.start_local, row.period.end_local) for row in blocks} == {
        (time(13, 30), time(14, 30))
    }
    assert all(row.resource_type is TEACHER and row.resource_id == 5 for row in blocks)
    assert days == frozenset((5, day) for day in tuesdays)


def test_f3_r28_a_school_with_the_lunch_rule_off_ignores_the_preference():
    assert _lunch_blocks([TUESDAY_1330], rule=None) == ((), frozenset())


def test_the_teacher_lunch_follows_the_alternation_week():
    starts = {5: date(2026, 9, 21)}

    blocks, _ = _lunch_blocks([(1, SECOND_WEEK, time(13, 30))], starts=starts)

    assert {row.period.school_date for row in blocks} == {date(2026, 9, 29)}


def _gap_candidate_on(monday):
    return CandidateSchedule(
        _lessons(
            (lunch_period(monday, time(12), time(12, 50)), 50),
            (lunch_period(monday, time(13), time(13, 50)), 50),
        )
    )


def test_f3_r28_the_school_window_is_not_applied_to_the_teacher_that_day():
    teacher_block = Unavailability(TEACHER, 100, lunch_period(MONDAY, time(14), time(15)))
    waived = lunch_snapshot(
        lunch_rule=LUNCH,
        unavailable=(teacher_block,),
        teacher_lunch_days=frozenset({(100, MONDAY)}),
    )
    unwaived = lunch_snapshot(lunch_rule=LUNCH)

    def lunch_violations(snapshot):
        report = validate_candidate(snapshot, _gap_candidate_on(MONDAY))
        return {
            (row.resource_type, row.resource_id)
            for row in report.violations
            if row.code is ValidationViolationCode.LUNCH_BREAK_VIOLATION
        }

    assert lunch_violations(unwaived) == {("class", 1), ("teacher", 100)}
    assert lunch_violations(waived) == {("class", 1)}


def test_f3_i04_a_lesson_on_a_blank_hour_of_a_submitted_teacher_is_rejected():
    monday = lunch_period(MONDAY, time(12), time(12, 50))
    tuesday = lunch_period(MONDAY + timedelta(days=1), time(12), time(12, 50))
    calendar = _calendar(
        (monday, tuesday),
        {10: (0, time(12), time(12, 50)), 11: (1, time(12), time(12, 50))},
    )
    hard, _ = _preference_unavailability(
        TEACHER, [(100, 10, AULAS, FIRST_WEEK)], calendar, submitted={100: None}
    )
    snapshot = lunch_snapshot(
        grid_slots=(GridSlot(0, time(12), time(12, 50)), GridSlot(1, time(12), time(12, 50))),
        unavailable=tuple(hard),
    )

    on_aulas = validate_candidate(snapshot, CandidateSchedule(_lessons((monday, 50))))
    on_blank = validate_candidate(snapshot, CandidateSchedule(_lessons((tuesday, 50))))

    assert ValidationViolationCode.RESOURCE_UNAVAILABLE not in {
        row.code for row in on_aulas.violations
    }
    assert ValidationViolationCode.RESOURCE_UNAVAILABLE in {row.code for row in on_blank.violations}


def test_the_validator_version_moves_with_the_new_rule():
    assert VALIDATOR_VERSION == "v9"
