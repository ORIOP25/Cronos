from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest

from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    GridSlot,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    TeacherPresenceRule,
    hand_over_future_lessons,
    split_consumed_lessons,
    split_uncredited_lessons,
)
from app.scheduler.domain.demand import ModuleCredit
from app.scheduler.domain.planned_credit import HandSetHours, TakenBack
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice

TZ = "Europe/Lisbon"
ORIGIN = date(2026, 9, 21)


def _period(day=ORIGIN, start=time(9), end=time(10)):
    return normalize_period(day, start, end, TZ)


def _assignment(**overrides) -> Assignment:
    values = {
        "assignment_id": 1,
        "class_ids": (1,),
        "subject_id": 10,
        "teacher_id": 100,
        "eligible_room_ids": frozenset({500}),
        "modules": (ModuleRequirement(1, 1, 60),),
    }
    values.update(overrides)
    return Assignment(**values)


def _snapshot(**overrides) -> PlanningSnapshot:
    values = {
        "strategy": SchedulingStrategy.COMPLETE_GENERATION,
        "origin": ORIGIN,
        "preferred_end_date": date(2026, 10, 30),
        "hard_end_date": date(2026, 11, 30),
        "timezone_name": TZ,
        "grid_slots": (GridSlot(0, time(9), time(10)),),
        "assignments": (_assignment(),),
        "executed_minutes": {},
        "blocked_dates": frozenset(),
        "unavailable": (),
    }
    values.update(overrides)
    return PlanningSnapshot(**values)


def test_snapshot_deep_copies_executed_minutes_so_aliases_cannot_mutate_it():
    executed = {1: {1: 0}}
    snapshot = _snapshot(executed_minutes=executed)

    executed[1][1] = 60

    assert snapshot.executed_minutes[1][1] == 0


def test_snapshot_refuses_unknown_timezone_and_date_order():
    with pytest.raises(ValueError):
        _snapshot(timezone_name="Mars/Olympus")
    with pytest.raises(ValueError):
        _snapshot(preferred_end_date=date(2026, 12, 1))


def test_snapshot_requires_unique_assignments_and_matching_debt_claims():
    with pytest.raises(ValueError):
        _snapshot(assignments=(_assignment(), _assignment()))
    with pytest.raises(ValueError):
        _snapshot(open_debt_minutes={7: 30})


def test_assignment_rejects_duplicate_modules_and_ids():
    with pytest.raises(ValueError):
        _assignment(modules=(ModuleRequirement(1, 1, 60), ModuleRequirement(1, 2, 30)))
    with pytest.raises(ValueError):
        _assignment(assignment_id=0)


def test_incoherent_period_instants_are_rejected_at_construction():
    period = _period()

    with pytest.raises(ValueError):
        replace(period, start_utc=datetime(2026, 9, 21, 6, 0, tzinfo=UTC))


def test_lesson_rejects_credit_above_physical_duration():
    with pytest.raises(ValueError):
        ScheduledLesson(
            lesson_id=1,
            assignment_id=1,
            period=_period(),
            room_id=500,
            credit_minutes=61,
            slices=(ModuleSlice(1, 1, 0, 61),),
        )


def test_grid_slot_rejects_invalid_weekday_and_duration():
    with pytest.raises(ValueError):
        GridSlot(7, time(9), time(10))
    with pytest.raises(ValueError):
        GridSlot(0, time(10), time(9))


def test_grid_weekdays_are_derived_from_concrete_slots():
    snapshot = _snapshot(
        grid_slots=(GridSlot(0, time(9), time(10)), GridSlot(2, time(9), time(10)))
    )

    assert snapshot.grid_weekdays == frozenset({0, 2})


def test_snapshot_caches_lunch_dispensed_teachers_and_recomputes_on_replace():
    snapshot = _snapshot(teacher_presence=(TeacherPresenceRule(100, lunch_required=False),))

    assert snapshot.lunch_dispensed_teacher_ids is snapshot.lunch_dispensed_teacher_ids
    assert snapshot.lunch_dispensed_teacher_ids == frozenset({100})

    replaced = replace(
        snapshot,
        teacher_presence=(TeacherPresenceRule(100, minimum_minutes=60, max_gap_minutes=30),),
    )

    assert replaced.lunch_dispensed_teacher_ids == frozenset()
    assert replaced.lunch_dispensed_teacher_ids is not snapshot.lunch_dispensed_teacher_ids


def test_assignment_accepts_sorted_classes_and_rejects_empty():
    assignment = _assignment(class_ids=(1, 2))

    assert assignment.class_ids == (1, 2)
    with pytest.raises(ValueError):
        _assignment(class_ids=())
    with pytest.raises(ValueError):
        _assignment(class_ids=(2, 1))
    with pytest.raises(ValueError):
        _assignment(class_ids=(1, 1))


def test_snapshot_rejects_unknown_self_and_cyclic_precedences():
    with pytest.raises(ValueError):
        _snapshot(precedences=((1, 99),))
    with pytest.raises(ValueError):
        _snapshot(precedences=((1, 1),))
    with pytest.raises(ValueError):
        _snapshot(
            assignments=(_assignment(), _assignment(assignment_id=2, class_ids=(2,))),
            precedences=((1, 2), (2, 1)),
        )


def test_snapshot_claim_classes_must_belong_to_their_unit():
    with pytest.raises(ValueError):
        _snapshot(
            open_debt_minutes={7: 30},
            claim_assignments={7: 1},
            claim_classes={7: 2},
        )
    snapshot = _snapshot(
        open_debt_minutes={7: 30},
        claim_assignments={7: 1},
        claim_classes={7: 1},
    )

    assert snapshot.claim_classes[7] == 1


def test_snapshot_without_joint_fields_keeps_the_legacy_defaults():
    snapshot = _snapshot()

    assert snapshot.precedences == ()
    assert dict(snapshot.claim_classes) == {}


def test_jointless_snapshot_serializes_the_legacy_shape_and_digest():
    from app.scheduler.domain.serialization import payload_digest, snapshot_to_dict

    payload = snapshot_to_dict(_snapshot())
    assignment = payload["assignments"][0]

    assert assignment["class_id"] == 1
    assert "class_ids" not in assignment
    assert "precedences" not in payload
    assert "claim_classes" not in payload
    assert "teacher_presence" not in payload
    assert payload_digest(payload) == (
        "2bca0796d98ace3edbd7c2ed3529f27c2d083b511a62f382c07d2983ab6269f1"
    )


def test_teacher_presence_rules_serialize_sorted_and_only_when_non_default():
    from app.scheduler.domain.serialization import (
        payload_digest,
        snapshot_from_dict,
        snapshot_to_dict,
    )

    snapshot = _snapshot(
        teacher_presence=(
            TeacherPresenceRule(teacher_id=50, minimum_minutes=180, max_gap_minutes=60),
            TeacherPresenceRule(teacher_id=100, lunch_required=False),
        )
    )
    payload = snapshot_to_dict(snapshot)

    assert payload["teacher_presence"] == [[50, True, 180, 60], [100, False, None, None]]
    assert snapshot_from_dict(payload).teacher_presence == snapshot.teacher_presence
    assert payload_digest(payload) != payload_digest(snapshot_to_dict(_snapshot()))


def test_snapshot_rejects_default_duplicate_or_unsorted_presence_rules():
    with pytest.raises(ValueError):
        _snapshot(teacher_presence=(TeacherPresenceRule(teacher_id=100),))
    with pytest.raises(ValueError):
        _snapshot(
            teacher_presence=(
                TeacherPresenceRule(teacher_id=100, lunch_required=False),
                TeacherPresenceRule(teacher_id=100, lunch_required=False),
            )
        )
    with pytest.raises(ValueError):
        _snapshot(
            teacher_presence=(
                TeacherPresenceRule(teacher_id=100, lunch_required=False),
                TeacherPresenceRule(teacher_id=50, lunch_required=False),
            )
        )


def test_joint_snapshot_roundtrip_keeps_classes_precedences_and_claims():
    from app.scheduler.domain.serialization import snapshot_from_dict, snapshot_to_dict

    snapshot = _snapshot(
        assignments=(_assignment(), _assignment(assignment_id=2, class_ids=(1, 2))),
        precedences=((1, 2),),
        open_debt_minutes={7: 30},
        claim_assignments={7: 2},
        claim_classes={7: 2},
    )

    payload = snapshot_to_dict(snapshot)
    restored = snapshot_from_dict(payload)

    assert payload["assignments"][1]["class_ids"] == [1, 2]
    assert payload["precedences"] == [[1, 2]]
    assert payload["claim_classes"] == [[7, 2]]
    assert restored.assignments[1].class_ids == (1, 2)
    assert restored.precedences == ((1, 2),)
    assert restored.claim_classes[7] == 2


def test_home_rooms_and_special_room_subjects_serialize_only_when_present():
    """❌ R14/I07: sem salas da turma nem disciplinas de sala própria, o digest não muda."""
    from app.scheduler.domain.candidate import HomeRoom
    from app.scheduler.domain.serialization import (
        payload_digest,
        snapshot_from_dict,
        snapshot_to_dict,
    )

    plain = snapshot_to_dict(_snapshot())
    with_home_room = _snapshot(home_rooms=(HomeRoom(class_id=1, room_id=500),))
    special = _snapshot(assignments=(_assignment(needs_special_room=True),))

    assert "home_rooms" not in plain
    assert "needs_special_room" not in plain["assignments"][0]
    home_payload = snapshot_to_dict(with_home_room)
    assert home_payload["home_rooms"] == [[1, 500]]
    assert payload_digest(home_payload) != payload_digest(plain)
    assert snapshot_from_dict(home_payload).home_rooms == with_home_room.home_rooms

    special_payload = snapshot_to_dict(special)
    assert special_payload["assignments"][0]["needs_special_room"] is True
    assert payload_digest(special_payload) != payload_digest(plain)
    assert snapshot_from_dict(special_payload).assignments[0].needs_special_room is True


def test_priority_weights_are_optional_and_round_trip_in_typology_snapshot():
    from dataclasses import replace

    from app.scheduler.domain.priorities import DEFAULT_LEVELS, PriorityWeights
    from app.scheduler.domain.serialization import (
        payload_digest,
        snapshot_from_dict,
        snapshot_to_dict,
    )
    from app.scheduler.lab.typology import build_typology_fixture

    snapshot = build_typology_fixture(12).snapshot
    legacy_payload = snapshot_to_dict(snapshot)

    assert snapshot.priority_weights is None
    assert "priority_weights" not in legacy_payload
    assert payload_digest(legacy_payload) == (
        "3074b4ae58dc616bc2df392a5c12c976892c79e6dbeace911fb995f303e99b49"
    )

    weighted_snapshot = replace(snapshot, priority_weights=PriorityWeights(DEFAULT_LEVELS))
    weighted_payload = snapshot_to_dict(weighted_snapshot)

    assert weighted_payload["priority_weights"] == dict(DEFAULT_LEVELS)
    assert snapshot_from_dict(weighted_payload) == weighted_snapshot


def test_priority_weights_round_trip_omits_subject_together_only_at_ignorar():
    from app.scheduler.domain.priorities import DEFAULT_LEVELS, PriorityWeights
    from app.scheduler.domain.serialization import snapshot_from_dict, snapshot_to_dict

    ignored = replace(
        _snapshot(),
        priority_weights=PriorityWeights({**DEFAULT_LEVELS, "subject_together": 0}),
    )
    ignored_payload = snapshot_to_dict(ignored)

    assert "subject_together" not in ignored_payload["priority_weights"]
    restored_ignored = snapshot_from_dict(ignored_payload)
    assert restored_ignored == ignored
    assert restored_ignored.priority_weights.subject_together == 0

    weighted = replace(_snapshot(), priority_weights=PriorityWeights(DEFAULT_LEVELS))
    weighted_payload = snapshot_to_dict(weighted)

    assert weighted_payload["priority_weights"]["subject_together"] == 2
    assert snapshot_from_dict(weighted_payload) == weighted


def _taught(lesson_id: int, assignment_id: int, day: date, teacher_id=None) -> ScheduledLesson:
    return ScheduledLesson(
        lesson_id=lesson_id,
        assignment_id=assignment_id,
        period=_period(day),
        room_id=500 + lesson_id,
        credit_minutes=60,
        slices=(ModuleSlice(lesson_id, 1, 0, 60),),
        teacher_id=teacher_id,
    )


def test_a_future_lesson_of_a_former_teacher_passes_to_the_current_teacher_of_its_unit():
    now = datetime(2026, 9, 20, tzinfo=UTC)
    past, future = date(2026, 9, 14), date(2026, 9, 21)
    lessons = [_taught(1, 1, past, teacher_id=7), _taught(2, 1, future, teacher_id=7)]

    kept = hand_over_future_lessons(lessons, {1: 100}, now_utc=now)

    assert [(row.lesson_id, row.teacher_id) for row in kept] == [(1, 7), (2, None)]


def test_a_handed_over_lesson_is_released_when_the_current_teacher_is_busy_then():
    now = datetime(2026, 9, 20, tzinfo=UTC)
    day = date(2026, 9, 21)
    lessons = [
        _taught(1, 1, day, teacher_id=7),
        _taught(2, 2, day),
        _taught(3, 1, date(2026, 9, 22), teacher_id=7),
    ]

    kept = hand_over_future_lessons(lessons, {1: 100, 2: 100}, now_utc=now)

    assert [row.lesson_id for row in kept] == [2, 3]


def test_of_two_handed_over_lessons_that_collide_the_earlier_one_stays():
    now = datetime(2026, 9, 20, tzinfo=UTC)
    day = date(2026, 9, 21)
    lessons = [_taught(5, 1, day, teacher_id=7), _taught(4, 2, day, teacher_id=8)]

    kept = hand_over_future_lessons(lessons, {1: 100, 2: 100}, now_utc=now)

    assert [row.lesson_id for row in kept] == [4]


def test_a_past_lesson_of_a_module_the_assignment_no_longer_holds_is_history_without_credit():
    held = _taught(1, 1, date(2026, 9, 14))
    left = replace(_taught(2, 1, date(2026, 9, 15)), slices=(ModuleSlice(2, 2, 0, 60),))

    credited, uncredited = split_uncredited_lessons([held, left], {1: _assignment()}, {})

    assert ([row.lesson_id for row in credited], [row.lesson_id for row in uncredited]) == (
        [1],
        [2],
    )


def test_hours_set_by_hand_hold_every_lesson_that_ended_before_them():
    first, second = (_taught(row, 1, date(2026, 9, 13 + row)) for row in (1, 2))

    def split(set_at, taken_back=None):
        hours = HandSetHours(set_at, taken_back or {})
        rows = split_consumed_lessons([first, second], {1: _assignment()}, {1: {1: 0}}, hours)
        return tuple([row.lesson_id for row in part] for part in rows)

    # The number holds them whatever its value.
    written = {(1, 1): second.period.end_utc}
    assert split(written) == ([1, 2], [])
    assert split({(1, 1): first.period.end_utc}) == ([1], [2])
    assert split({(1, 1): first.period.end_utc - timedelta(minutes=1)}) == ([], [1, 2])
    # Another class, another module, or no number at all.
    for other in ({(3, 1): second.period.end_utc}, {(1, 9): second.period.end_utc}, {}):
        assert split(other) == ([], [1, 2])
    # A lesson of the total that lost its hours afterwards is no longer in it.
    after = second.period.end_utc + timedelta(minutes=1)
    lost = TakenBack(after, (ModuleCredit(1, 60),))
    assert split(written, {("1", 1): lost}) == ([2], [1])
    assert split(written, {("1", 2): lost}) == ([1, 2], [])


@pytest.mark.parametrize(
    ("classes", "joint_minutes", "held"),
    [
        pytest.param((1, 2), 0, True, id="written-for-every-class"),
        pytest.param((1,), 59, False, id="the-other-class-still-needs-the-hour"),
        pytest.param((1,), 60, True, id="the-joint-progress-already-reaches-it"),
    ],
)
def test_a_number_for_one_class_never_takes_the_joint_lesson_from_the_other(
    classes, joint_minutes, held
):
    lesson = _taught(1, 1, date(2026, 9, 14))
    unit = _assignment(class_ids=(1, 2))
    hours = HandSetHours({(row, 1): lesson.period.end_utc for row in classes})

    consumed, _active = split_consumed_lessons([lesson], {1: unit}, {1: {1: joint_minutes}}, hours)

    assert bool(consumed) is held


def test_a_lesson_that_overflows_to_the_next_module_is_held_by_its_hours():
    unit = _assignment(modules=(ModuleRequirement(1, 1, 60), ModuleRequirement(2, 2, 600)))
    lesson = _taught(1, 1, date(2026, 9, 14))
    hours = HandSetHours({(unit.class_ids[0], 2): lesson.period.end_utc})

    assert split_consumed_lessons([lesson], {1: unit}, {1: {1: 60}}, hours) == ((lesson,), ())
    assert split_consumed_lessons([lesson], {1: unit}, {1: {}}, hours) == ((), (lesson,))


def test_split_uncredited_lessons_sends_partial_room_overflow_in_closed_assignment_to_uncredited():
    assignment = _assignment(modules=(ModuleRequirement(1, 1, 60),))
    yesterday = _taught(1, 1, date(2026, 9, 14))

    credited, uncredited = split_uncredited_lessons([yesterday], {1: assignment}, {1: {1: 60}})

    assert (credited, [row.lesson_id for row in uncredited]) == ((), [1])
