"""Phase 3 S2: school availability marks, alternation and teacher lunch in the engine.

The pure readers are exercised without a database: ``_preference_unavailability``
turns marks into hard and soft unavailability (W06, W07) and
``teacher_lunch_blocks`` turns a teacher's lunch choice into a forbidden interval
and a school-window exemption (W08).
"""

from collections import defaultdict
from datetime import date, time, timedelta

from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    GridSlot,
    LunchRule,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    TeacherPresenceRule,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import (
    VALIDATOR_VERSION,
    ValidationViolationCode,
    validate_candidate,
)
from app.scheduler.domain.priority_metrics import measure_priority_metrics
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice
from app.scheduler.domain.serialization import (
    candidate_digest,
    snapshot_from_dict,
    snapshot_to_dict,
)
from app.scheduler.domain.teacher_presence import teacher_lunch_blocks
from app.scheduler.infrastructure.constructive import construct_schedule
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
CLASS = UnavailableResource.CLASS
FIRST_WEEK, SECOND_WEEK = 1, 2


def _rows(*cells):
    """(timeslot_id, score) pairs of resource 1 in week 1."""
    return [(1, timeslot_id, score, FIRST_WEEK) for timeslot_id, score in cells]


def test_f3_r09_a_teacher_without_proposal_is_eligible_at_every_hour():
    calendar = _calendar((period(0), period(1), period(2)), SIGNATURES)

    hard, soft, _ = _preference_unavailability(TEACHER, [], calendar, submitted={})

    assert hard == []
    assert soft == []


def test_f3_r09_rows_of_a_teacher_that_did_not_submit_are_ignored():
    calendar = _calendar((period(0), period(1)), SIGNATURES)

    hard, soft, _ = _preference_unavailability(TEACHER, _rows((10, AULAS)), calendar, submitted={})

    assert (hard, soft) == ([], [])


def test_f3_r10_a_submitted_teacher_is_ineligible_where_the_cell_is_blank():
    periods = (period(0), period(1), period(2))
    calendar = _calendar(periods, SIGNATURES)

    hard, soft, _ = _preference_unavailability(
        TEACHER, _rows((10, AULAS)), calendar, submitted={1: None}
    )

    assert {row.period for row in hard} == {periods[1], periods[2]}
    assert all(row.resource_type is TEACHER and row.resource_id == 1 for row in hard)
    assert soft == []


def test_a_submitted_resource_without_any_row_is_blank_everywhere():
    periods = (period(0), period(1))
    calendar = _calendar(periods, SIGNATURES)

    hard, soft, _ = _preference_unavailability(
        UnavailableResource.CLASS, [], calendar, submitted={7: None}
    )

    assert {row.period for row in hard} == set(periods)
    assert soft == []


def test_adicionais_and_cargos_are_soft_and_aulas_weighs_nothing():
    periods = (period(0), period(1), period(2))
    calendar = _calendar(periods, SIGNATURES)

    hard, soft, _ = _preference_unavailability(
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

    hard, soft, _ = _preference_unavailability(
        TEACHER, [], calendar, submitted={}, extra_preferred=[(1, 10)]
    )

    assert hard == []
    assert {row.period for row in soft} == {periods[1], periods[2]}


def test_extra_preferred_adds_to_the_aulas_coverage_of_a_submitted_teacher():
    periods = (period(0), period(1), period(2))
    calendar = _calendar(periods, SIGNATURES)

    hard, soft, _ = _preference_unavailability(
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
MONDAY_9_10 = (None, 0, time(9), time(10))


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
    hard, soft, _ = _preference_unavailability(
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

    hard, _, _ = _preference_unavailability(
        TEACHER,
        [(1, 10, AULAS, SECOND_WEEK)],
        calendar,
        submitted={1: ALTERNATION_START},
    )

    assert {row.period.school_date for row in hard} == {mondays[0], mondays[2]}


def test_without_an_alternation_start_week_one_applies_every_week():
    mondays = _mondays(ALTERNATION_START, 4)
    calendar = _calendar(_monday_periods(mondays), {10: MONDAY_9_10})

    hard, _, _ = _preference_unavailability(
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


def _presence_snapshot(
    *,
    grid_slots,
    unavailable=(),
    lunch_rule,
    teacher_presence=(),
    teacher_lunch_days=frozenset(),
    teacher_lunch_blocks=(),
    minutes=360,
):
    return lunch_snapshot(
        grid_slots=tuple(grid_slots),
        assignments=(
            Assignment(
                assignment_id=1,
                class_ids=(1,),
                subject_id=10,
                teacher_id=100,
                eligible_room_ids=frozenset({500}),
                modules=(ModuleRequirement(1, 1, minutes),),
            ),
        ),
        unavailable=tuple(unavailable),
        lunch_rule=lunch_rule,
        teacher_presence=tuple(teacher_presence),
        teacher_lunch_days=teacher_lunch_days,
        teacher_lunch_blocks=tuple(teacher_lunch_blocks),
    )


def _hour_slots(*hours):
    return tuple(GridSlot(0, time(hour), time(hour + 1)) for hour in hours)


def _hour_lessons_schedule(day, *hours):
    lessons = [
        ScheduledLesson(
            lesson_id=index,
            assignment_id=1,
            period=lunch_period(day, time(hour), time(hour + 1)),
            room_id=500,
            credit_minutes=60,
            slices=(ModuleSlice(index, 1, (index - 1) * 60, 60),),
        )
        for index, hour in enumerate(hours, start=1)
    ]
    return CandidateSchedule(tuple(lessons))


def test_f3_r28_own_lunch_day_replaces_the_school_window_under_teacher_presence():
    # School window 11h-12h is free (class lunch too). With the school split the
    # morning (09h-11h) is below the 3 h minimum. The teacher's own lunch at
    # 13h-14h splits the day into 09h-13h (3 h with a 1 h gap) and 14h-17h (3 h).
    own_lunch = lunch_period(MONDAY, time(13), time(14))
    grid = _hour_slots(9, 10, 11, 12, 13, 14, 15, 16)
    snapshot = _presence_snapshot(
        grid_slots=grid,
        unavailable=(Unavailability(TEACHER, 100, own_lunch),),
        lunch_rule=LunchRule(time(11), time(12), 60),
        teacher_presence=(TeacherPresenceRule(100, True, 180, 60),),
        teacher_lunch_days=frozenset({(100, MONDAY)}),
    )
    schedule = _hour_lessons_schedule(MONDAY, 9, 10, 12, 14, 15, 16)

    report = validate_candidate(snapshot, schedule)

    codes = {row.code for row in report.violations}
    assert ValidationViolationCode.TEACHER_PRESENCE_VIOLATION not in codes
    assert report.valid is True


def test_f3_r28_the_teacher_own_lunch_interval_is_not_a_presence_gap():
    # No school lunch requirement: the whole day is one presence. The only empty
    # grid block between 09h and 16h is the teacher's own lunch at 13h-14h.
    own_lunch = lunch_period(MONDAY, time(13), time(14))
    grid = _hour_slots(9, 10, 11, 12, 13, 14, 15)
    snapshot = _presence_snapshot(
        grid_slots=grid,
        unavailable=(Unavailability(TEACHER, 100, own_lunch),),
        lunch_rule=LunchRule(time(12), time(14), 60),
        teacher_presence=(TeacherPresenceRule(100, False, 180, 0),),
        teacher_lunch_days=frozenset({(100, MONDAY)}),
    )
    schedule = _hour_lessons_schedule(MONDAY, 9, 10, 11, 12, 14, 15)

    report = validate_candidate(snapshot, schedule)

    codes = {row.code for row in report.violations}
    assert ValidationViolationCode.TEACHER_PRESENCE_VIOLATION not in codes
    assert report.valid is True


def test_f3_r28_own_lunch_minutes_are_not_counted_in_the_teacher_gap_metric():
    own_lunch = lunch_period(MONDAY, time(13), time(14))
    grid = _hour_slots(9, 10, 11, 12, 13, 14, 15)
    snapshot = _presence_snapshot(
        grid_slots=grid,
        unavailable=(Unavailability(TEACHER, 100, own_lunch),),
        lunch_rule=LunchRule(time(12), time(13), 60),
        teacher_lunch_days=frozenset({(100, MONDAY)}),
    )
    schedule = _hour_lessons_schedule(MONDAY, 9, 10, 11, 12, 14, 15)

    metrics = measure_priority_metrics(snapshot, schedule)

    assert metrics["teacher_gaps"] == 0
    assert metrics["class_gaps"] == 60


def test_f3_i04_a_lesson_on_a_blank_hour_of_a_submitted_teacher_is_rejected():
    monday = lunch_period(MONDAY, time(12), time(12, 50))
    tuesday = lunch_period(MONDAY + timedelta(days=1), time(12), time(12, 50))
    calendar = _calendar(
        (monday, tuesday),
        {10: (None, 0, time(12), time(12, 50)), 11: (None, 1, time(12), time(12, 50))},
    )
    hard, _, _ = _preference_unavailability(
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


def test_f3_r28_teacher_lunch_blocks_survive_serialization():
    own_lunch = Unavailability(TEACHER, 100, lunch_period(MONDAY, time(13), time(14)))
    snapshot = _presence_snapshot(
        grid_slots=_hour_slots(13, 14),
        unavailable=(own_lunch,),
        lunch_rule=LUNCH,
        teacher_lunch_days=frozenset({(100, MONDAY)}),
        teacher_lunch_blocks=(own_lunch,),
        minutes=60,
    )
    restored = snapshot_from_dict(snapshot_to_dict(snapshot))

    assert restored.teacher_lunch_blocks == (own_lunch,)
    assert restored.teacher_lunch_days == frozenset({(100, MONDAY)})


def test_f3_r28_construction_and_exact_placement_respect_own_lunch_presence():
    from app.scheduler.infrastructure.placement_model import solve_placement

    own_lunch = Unavailability(TEACHER, 100, lunch_period(MONDAY, time(13), time(14)))
    grid = _hour_slots(9, 10, 11, 12, 13, 14, 15, 16)
    periods = tuple(lunch_period(MONDAY, time(hour), time(hour + 1)) for hour in range(9, 17))
    snapshot = _presence_snapshot(
        grid_slots=grid,
        unavailable=(own_lunch,),
        lunch_rule=LunchRule(time(11), time(12), 60),
        teacher_presence=(TeacherPresenceRule(100, True, 180, 60),),
        teacher_lunch_days=frozenset({(100, MONDAY)}),
        teacher_lunch_blocks=(own_lunch,),
    )

    constructed = construct_schedule(snapshot, periods)
    placed = solve_placement(snapshot, periods, time_limit_seconds=10).candidate

    assert constructed is not None and validate_candidate(snapshot, constructed).valid
    assert placed is not None and validate_candidate(snapshot, placed).valid


def test_f3_r28_own_lunch_blocked_by_a_protected_lesson_is_not_a_choice():
    from app.scheduler.infrastructure.placement_model import solve_placement

    grid = _hour_slots(9, 10, 11, 12, 13, 14, 15, 16)
    periods = tuple(lunch_period(MONDAY, time(hour), time(hour + 1)) for hour in range(9, 17))
    free_lunch = Unavailability(TEACHER, 100, lunch_period(MONDAY, time(12), time(13)))
    blocked_lunch = Unavailability(TEACHER, 100, lunch_period(MONDAY, time(13), time(14)))
    blocked_class = Unavailability(CLASS, 1, lunch_period(MONDAY, time(14), time(15)))
    protected = ScheduledLesson(
        lesson_id=1,
        assignment_id=2,
        period=lunch_period(MONDAY, time(13), time(14)),
        room_id=501,
        credit_minutes=60,
        slices=(ModuleSlice(1, 20, 0, 60),),
    )
    snapshot = lunch_snapshot(
        grid_slots=grid,
        assignments=(
            Assignment(
                assignment_id=1,
                class_ids=(1,),
                subject_id=10,
                teacher_id=100,
                eligible_room_ids=frozenset({500}),
                modules=(ModuleRequirement(1, 1, 240),),
            ),
            Assignment(
                assignment_id=2,
                class_ids=(1,),
                subject_id=10,
                teacher_id=100,
                eligible_room_ids=frozenset({501}),
                modules=(ModuleRequirement(20, 1, 60),),
            ),
        ),
        unavailable=(free_lunch, blocked_lunch, blocked_class),
        lunch_rule=LunchRule(time(12), time(14), 60),
        teacher_presence=(TeacherPresenceRule(100, True, 120, 0),),
        teacher_lunch_days=frozenset({(100, MONDAY)}),
        teacher_lunch_blocks=(free_lunch, blocked_lunch),
        protected_lessons=(protected,),
    )

    placed = solve_placement(snapshot, periods, time_limit_seconds=10)

    assert placed.candidate is None


# --- F3-R33: the legacy four levels and the converted marks give the same schedule ---

OLD_IMPOSSIBLE, OLD_AVOID, OLD_NEUTRAL, OLD_PREFERRED = -1, 0, 1, 2
MARKS_MONDAY = date(2026, 9, 14)
MARKS_HOURS = (9, 10, 11, 12)
MARKS_DAYS = 5


def _legacy_unavailability(resource_type, rows, calendar, extra_preferred=()):
    """The four-level reader of 6686bcdf, kept as the oracle for F3-I08."""
    preferred = defaultdict(set)
    for resource_id, timeslot_id, score in rows:
        if score == OLD_PREFERRED:
            preferred[resource_id].add(timeslot_id)
    for resource_id, timeslot_id in extra_preferred:
        preferred[resource_id].add(timeslot_id)
    hard, soft = [], []
    for resource_id, timeslot_id, score in rows:
        signature = calendar.signature_by_timeslot.get(timeslot_id)
        if signature is None:
            continue
        target = hard if score == OLD_IMPOSSIBLE else soft if score == OLD_AVOID else None
        if target is not None:
            target.extend(
                Unavailability(resource_type, resource_id, row)
                for row in calendar.periods_by_signature.get(signature, ())
            )
    for resource_id, timeslot_ids in sorted(preferred.items()):
        for row in calendar.periods:
            signature = (row.building_id, row.school_date.weekday(), row.start_local, row.end_local)
            matching = calendar.timeslots_by_signature.get(signature)
            if matching and matching.isdisjoint(timeslot_ids):
                soft.append(Unavailability(resource_type, resource_id, row))
    return tuple(hard), tuple(soft)


def _marks_periods():
    return tuple(
        normalize_period(MARKS_MONDAY + timedelta(days=day), time(hour), time(hour + 1), TZ)
        for day in range(MARKS_DAYS)
        for hour in MARKS_HOURS
    )


def _marks_calendar(periods):
    signatures = {}
    ids = {}
    for index, (day, hour) in enumerate(
        (day, hour) for day in range(MARKS_DAYS) for hour in MARKS_HOURS
    ):
        timeslot_id = 100 + index
        signatures[timeslot_id] = (None, day, time(hour), time(hour + 1))
        ids[(day, hour)] = timeslot_id
    return _calendar(periods, signatures), ids


def _marks_snapshot(periods, *, unavailable, soft):
    grid_slots = tuple(
        dict.fromkeys(
            GridSlot(row.school_date.weekday(), row.start_local, row.end_local) for row in periods
        )
    )
    return PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=MARKS_MONDAY,
        preferred_end_date=MARKS_MONDAY + timedelta(days=MARKS_DAYS - 1),
        hard_end_date=MARKS_MONDAY + timedelta(days=MARKS_DAYS - 1),
        timezone_name=TZ,
        grid_slots=grid_slots,
        assignments=(
            Assignment(
                assignment_id=1,
                class_ids=(1,),
                subject_id=1,
                teacher_id=1,
                eligible_room_ids=frozenset({101}),
                modules=(ModuleRequirement(10, 1, 60),),
            ),
            Assignment(
                assignment_id=2,
                class_ids=(1,),
                subject_id=2,
                teacher_id=2,
                eligible_room_ids=frozenset({102}),
                modules=(ModuleRequirement(20, 1, 60),),
            ),
        ),
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=tuple(unavailable),
        soft_unavailable=tuple(soft),
    )


def test_f3_r33_the_converted_marks_produce_the_same_candidate_digest_as_the_four_levels():
    periods = _marks_periods()
    calendar, ids = _marks_calendar(periods)
    teacher_rows = [
        (1, ids[(0, 9)], OLD_PREFERRED),
        (1, ids[(0, 10)], OLD_NEUTRAL),
        (1, ids[(0, 11)], OLD_AVOID),
        (1, ids[(0, 12)], OLD_IMPOSSIBLE),
    ]
    class_rows = [
        (1, ids[(0, 9)], OLD_PREFERRED),
        (1, ids[(0, 10)], OLD_AVOID),
        (1, ids[(0, 11)], OLD_IMPOSSIBLE),
    ]
    extra_preferred = [(2, ids[(0, 9)])]
    old_teacher_hard, old_teacher_soft = _legacy_unavailability(
        TEACHER, teacher_rows, calendar, extra_preferred=extra_preferred
    )
    old_class_hard, old_class_soft = _legacy_unavailability(CLASS, class_rows, calendar)
    old_snapshot = _marks_snapshot(
        periods,
        unavailable=(*old_teacher_hard, *old_class_hard),
        soft=(*old_teacher_soft, *old_class_soft),
    )

    # Conversion 0017: preferred spots (including teacher_preferred) are Aulas,
    # every other cell of a submitted resource is Adicionais, and Impossivel is blank.
    new_teacher_rows = [
        (1, ids[(day, hour)], AULAS if (day, hour) == (0, 9) else ADICIONAIS)
        for day in range(MARKS_DAYS)
        for hour in MARKS_HOURS
        if (day, hour) != (0, 12)
    ]
    new_class_rows = [
        (1, ids[(day, hour)], AULAS if (day, hour) == (0, 9) else ADICIONAIS)
        for day in range(MARKS_DAYS)
        for hour in MARKS_HOURS
        if (day, hour) != (0, 11)
    ]
    new_teacher_hard, new_teacher_soft, _ = _preference_unavailability(
        TEACHER,
        [(resource, timeslot, score, FIRST_WEEK) for resource, timeslot, score in new_teacher_rows],
        calendar,
        submitted={1: None},
        extra_preferred=extra_preferred,
    )
    new_class_hard, new_class_soft, _ = _preference_unavailability(
        CLASS,
        [(resource, timeslot, score, FIRST_WEEK) for resource, timeslot, score in new_class_rows],
        calendar,
        submitted={1: None},
    )
    new_snapshot = _marks_snapshot(
        periods,
        unavailable=(*new_teacher_hard, *new_class_hard),
        soft=(*new_teacher_soft, *new_class_soft),
    )

    old_candidate = construct_schedule(old_snapshot, periods)
    new_candidate = construct_schedule(new_snapshot, periods)

    assert set(old_snapshot.soft_unavailable) != set(new_snapshot.soft_unavailable)
    assert old_candidate is not None and new_candidate is not None
    assert candidate_digest(old_candidate) == candidate_digest(new_candidate)


def test_the_validator_version_moves_with_the_new_rule():
    assert int(VALIDATOR_VERSION.removeprefix("v")) >= 14
