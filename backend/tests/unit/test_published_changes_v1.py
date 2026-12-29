"""Published lessons that change (W07) and debt deferred by the published period (W22).

Domain proof without database: every cause has one exact code and PT-PT label, a
teacher handover reports the free and busy cases, and the W22 debt reduction keeps
every claim key and never goes below the minutes already held on protected lessons.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, time

from app.scheduler.domain.calendar import Period, normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    GridSlot,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    Unavailability,
    UnavailableResource,
    hand_over_future_lessons,
)
from app.scheduler.domain.capacity import debt_after_published_period, release_reason_from_window
from app.scheduler.domain.debt import RecoveryAllocation
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice
from app.scheduler.domain.published_changes import (
    BUSY_MEETING_ROLE_OR_SUB,
    CLASS_CLOSED_OR_FCT,
    CLASS_UNAVAILABLE,
    DAY_SWAP,
    LESSONS_MERGED_OR_SPLIT,
    MODULE_HELD,
    MODULE_RETIRED_OR_SHORTENED,
    NEW_TEACHER_BUSY,
    OTHER,
    ROOM_UNAVAILABLE,
    SCHOOL_CLOSED,
    SCHOOL_RULE,
    SUBJECT_REMOVED,
    TEACHER_CHANGED,
    TEACHER_UNAVAILABLE,
    cause_label,
    published_lesson_changes,
    unresolved_lesson_cause,
)

NOW = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)
DAY = date(2026, 9, 7)
NEXT_DAY = date(2026, 9, 8)
PUBLISHED_UNTIL = date(2026, 9, 30)

EXPECTED_CAUSES = {
    SCHOOL_CLOSED: "Fecho da escola",
    CLASS_CLOSED_OR_FCT: "Turma sem aulas ou em FCT",
    DAY_SWAP: "Troca de dia",
    TEACHER_UNAVAILABLE: "Professor indisponível",
    CLASS_UNAVAILABLE: "Turma indisponível",
    ROOM_UNAVAILABLE: "Sala indisponível",
    BUSY_MEETING_ROLE_OR_SUB: "Ocupado por reunião, cargo ou substituição",
    SCHOOL_RULE: "Regra da escola",
    MODULE_HELD: "Módulo adiado",
    MODULE_RETIRED_OR_SHORTENED: "Módulo retirado ou encurtado",
    SUBJECT_REMOVED: "Disciplina retirada da turma",
    LESSONS_MERGED_OR_SPLIT: "Aulas juntadas ou separadas",
    TEACHER_CHANGED: "Mudou de professor",
    NEW_TEACHER_BUSY: "Professor novo já ocupado",
}
ALL_LABELS = {**EXPECTED_CAUSES, OTHER: "Outra razão"}


def _period(day: date, hour: int = 9) -> Period:
    return normalize_period(day, time(hour, 0), time(hour + 1, 0), "Europe/Lisbon")


def _assignment(
    assignment_id: int = 1,
    *,
    teacher_id: int = 7,
    class_ids: tuple[int, ...] = (1,),
    subject_id: int = 3,
    minutes: int = 120,
) -> Assignment:
    return Assignment(
        assignment_id=assignment_id,
        class_ids=class_ids,
        subject_id=subject_id,
        teacher_id=teacher_id,
        eligible_room_ids=frozenset({3}),
        modules=(ModuleRequirement(1, 1, minutes),),
    )


def _lesson(
    lesson_id: int,
    day: date,
    *,
    hour: int = 9,
    assignment_id: int = 1,
    room_id: int = 3,
    credit: int = 60,
    offset: int = 0,
    teacher_id: int | None = None,
) -> ScheduledLesson:
    return ScheduledLesson(
        lesson_id=lesson_id,
        assignment_id=assignment_id,
        period=_period(day, hour),
        room_id=room_id,
        credit_minutes=credit,
        slices=(ModuleSlice(lesson_id, 1, offset, credit),),
        teacher_id=teacher_id,
    )


class _Rules:
    def __init__(self, *, blocks: bool = False, held: bool = False) -> None:
        self._blocks = blocks
        self._held = held

    def blocks(self, assignment_id: int, period: object) -> bool:
        return self._blocks

    def module_held(self, assignment_id: int, module_id: int, day: date) -> bool:
        return self._held


def test_f6_r33_all_14_causes_and_other_fallback():
    assert len(EXPECTED_CAUSES) == 14
    assert {code: cause_label(code) for code in EXPECTED_CAUSES} == EXPECTED_CAUSES
    assert cause_label("UNKNOWN") == "Outra razão"
    assert ALL_LABELS[OTHER] == "Outra razão"

    assignment = _assignment()
    lesson = _lesson(1, DAY)
    base = {
        "now_utc": NOW,
        "protected_dates": frozenset({DAY}),
        "blocked_dates": frozenset(),
        "class_blocked_dates": {},
        "unavailable": (),
    }

    def release(**changes: object) -> str | None:
        arguments = {**base, **changes}
        return release_reason_from_window(lesson, assignment, **arguments)

    assert release(blocked_dates=frozenset({DAY})) == SCHOOL_CLOSED
    assert release(class_blocked_dates={1: frozenset({DAY})}) == CLASS_CLOSED_OR_FCT
    assert release(unavailable=(Unavailability(UnavailableResource.TEACHER, 7, _period(DAY)),)) == (
        TEACHER_UNAVAILABLE
    )
    assert (
        release(
            unavailable=(
                Unavailability(UnavailableResource.CLASS, 1, _period(DAY), origin="class"),
            )
        )
        == CLASS_UNAVAILABLE
    )
    assert (
        release(
            unavailable=(Unavailability(UnavailableResource.ROOM, 3, _period(DAY), origin="room"),)
        )
        == ROOM_UNAVAILABLE
    )
    for origin in ("meeting", "role", "substitution"):
        assert (
            release(
                unavailable=(
                    Unavailability(
                        UnavailableResource.TEACHER,
                        7,
                        _period(DAY),
                        origin=origin,
                    ),
                )
            )
            == BUSY_MEETING_ROLE_OR_SUB
        )
    assert release(school_rules=_Rules(blocks=True)) == SCHOOL_RULE
    assert release(school_rules=_Rules(held=True)) == MODULE_HELD
    assert release() is None

    assert unresolved_lesson_cause(owner_units=set(), total_pairs=2, owned_pairs=0) == (
        SUBJECT_REMOVED
    )
    assert unresolved_lesson_cause(owner_units={1, 2}, total_pairs=2, owned_pairs=2) == (
        LESSONS_MERGED_OR_SPLIT
    )
    assert unresolved_lesson_cause(owner_units={1}, total_pairs=2, owned_pairs=1) == (
        MODULE_RETIRED_OR_SHORTENED
    )

    for code, label in ALL_LABELS.items():
        rows = published_lesson_changes(
            [lesson],
            [],
            published_until=PUBLISHED_UNTIL,
            now_utc=NOW,
            teacher_by_assignment={1: 7},
            reasons={1: code},
        )
        assert rows[0]["change_type"] == "REMOVED"
        assert rows[0]["reason_code"] == code
        assert rows[0]["reason_label"] == label

    fallback = published_lesson_changes(
        [lesson],
        [],
        published_until=PUBLISHED_UNTIL,
        now_utc=NOW,
        teacher_by_assignment={1: 7},
    )
    assert fallback[0]["reason_code"] == OTHER
    assert fallback[0]["reason_label"] == "Outra razão"

    moved = published_lesson_changes(
        [lesson],
        [_lesson(1, NEXT_DAY)],
        published_until=PUBLISHED_UNTIL,
        now_utc=NOW,
        teacher_by_assignment={1: 7},
        reasons={1: DAY_SWAP},
    )
    assert moved[0]["change_type"] == "MOVED"
    assert moved[0]["reason_code"] == DAY_SWAP
    assert moved[0]["reason_label"] == "Troca de dia"

    assert (
        published_lesson_changes(
            [lesson],
            [],
            published_until=None,
            now_utc=NOW,
            teacher_by_assignment={1: 7},
            reasons={1: SCHOOL_CLOSED},
        )
        == []
    )
    assert Unavailability(UnavailableResource.TEACHER, 7, _period(DAY)).origin is None


def test_f6_r47_teacher_swap_with_one_busy_and_one_free():
    free = _lesson(1, DAY, teacher_id=7)
    busy = _lesson(2, NEXT_DAY, teacher_id=7)
    other = _lesson(3, NEXT_DAY, assignment_id=2, teacher_id=None)
    causes: dict[int, str] = {}

    kept = hand_over_future_lessons(
        [free, busy, other],
        {1: 8, 2: 8},
        now_utc=NOW,
        causes=causes,
    )

    assert causes == {1: TEACHER_CHANGED, 2: NEW_TEACHER_BUSY}
    assert {row.lesson_id for row in kept} == {1, 3}
    assert next(row for row in kept if row.lesson_id == 1).teacher_id is None

    rows = published_lesson_changes(
        [free, busy],
        kept,
        published_until=PUBLISHED_UNTIL,
        now_utc=NOW,
        teacher_by_assignment={1: 8, 2: 8},
        reasons=causes,
        class_ids_by_lesson={1: (1,), 2: (1,)},
        subject_by_lesson={1: 1, 2: 1},
    )

    assert [
        (row["lesson_id"], row["change_type"], row["reason_code"], row["reason_label"])
        for row in rows
    ] == [
        (1, "TEACHER_CHANGED", TEACHER_CHANGED, "Mudou de professor"),
        (2, "REMOVED", NEW_TEACHER_BUSY, "Professor novo já ocupado"),
    ]


def _w22_snapshot(reservations: tuple[RecoveryAllocation, ...] = ()) -> PlanningSnapshot:
    first = _lesson(1, DAY, credit=60, offset=0)
    second = _lesson(2, date(2026, 9, 14), credit=60, offset=60)
    return PlanningSnapshot(
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        origin=date(2026, 9, 1),
        preferred_end_date=date(2026, 9, 30),
        hard_end_date=date(2026, 10, 31),
        timezone_name="Europe/Lisbon",
        grid_slots=(GridSlot(0, time(9, 0), time(10, 0)),),
        assignments=(_assignment(minutes=160),),
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=(),
        protected_lessons=(first, second),
        protected_dates=frozenset({DAY, date(2026, 9, 14)}),
        now_utc=NOW,
        active_version_id=1,
        reservations=reservations,
        open_debt_minutes={10: 60, 11: 60},
        claim_assignments={10: 1, 11: 1},
    )


def test_w22_debt_after_published_period_only_defers_published_excess():
    snapshot = _w22_snapshot(reservations=(RecoveryAllocation(1, 1, 10, 20),))

    outcome = debt_after_published_period(snapshot, stability_dates=frozenset())

    assert outcome is not None
    debt, deferred = outcome
    assert set(debt) == {10, 11}
    assert debt == {10: 20, 11: 40}
    # The oldest claim never falls below the 20 minutes already held on a protected lesson.
    assert debt[10] >= 20
    assert deferred == {(1, 1): 60}

    # With the same lessons inside the stability window, the debt would not fit either.
    stable = frozenset({DAY, date(2026, 9, 14)})
    assert debt_after_published_period(snapshot, stability_dates=stable) is None

    empty = replace(
        snapshot,
        open_debt_minutes={},
        claim_assignments={},
        reservations=(),
    )
    assert debt_after_published_period(empty, stability_dates=frozenset()) == ({}, {})


def test_review_origins_rule_and_day_swap_map_to_expected_causes():
    from app.scheduler.domain.capacity import release_reason_from_window
    from app.scheduler.domain.published_changes import DAY_SWAP, SCHOOL_RULE

    lesson = _lesson(1, DAY)
    assignment = _assignment()
    rule_unavail = Unavailability.physical(
        UnavailableResource.TEACHER, assignment.teacher_id, lesson.period, origin="rule"
    )
    swap_unavail = Unavailability.physical(
        UnavailableResource.TEACHER, assignment.teacher_id, lesson.period, origin="day_swap"
    )
    assert (
        release_reason_from_window(
            lesson,
            assignment,
            now_utc=NOW,
            protected_dates=frozenset({DAY}),
            blocked_dates=frozenset(),
            class_blocked_dates={},
            unavailable=(rule_unavail,),
        )
        == SCHOOL_RULE
    )
    assert (
        release_reason_from_window(
            lesson,
            assignment,
            now_utc=NOW,
            protected_dates=frozenset({DAY}),
            blocked_dates=frozenset(),
            class_blocked_dates={},
            unavailable=(swap_unavail,),
        )
        == DAY_SWAP
    )
