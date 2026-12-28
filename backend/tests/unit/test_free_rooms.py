"""Free rooms: the pure rule for free intervals and closed room hours."""

from datetime import date, time

from app.scheduler.domain.free_rooms import closed_hours, free_intervals
from app.scheduler.domain.school_rules import (
    RuleKind,
    RuleStatus,
    RuleTarget,
    SchoolRule,
    TargetKind,
    TargetRole,
)


def _blocks(*hours: tuple[int, int]) -> list[tuple[time, time]]:
    return [(time(start), time(end)) for start, end in hours]


def _rule(
    kind: RuleKind,
    *,
    rooms: tuple[int, ...] = (7,),
    audience: tuple[RuleTarget, ...] = (),
    start_time: time | None = None,
    end_time: time | None = None,
    **kwargs,
) -> SchoolRule:
    targets = (
        *(RuleTarget(TargetKind.ROOM, room_id) for room_id in rooms),
        *audience,
    )
    return SchoolRule(
        kind=kind,
        targets=targets,
        target_count=len(targets),
        status=RuleStatus.ACTIVE,
        start_time=start_time,
        end_time=end_time,
        **kwargs,
    )


def test_free_intervals_join_consecutive_blocks_across_a_break():
    blocks = _blocks((9, 10), (10, 11), (11, 12))

    across_break = [(time(9), time(10)), (time(10, 15), time(11))]
    assert free_intervals(across_break, []) == [(time(9), time(11))]
    assert free_intervals(blocks, [(time(10), time(11))]) == [
        (time(9), time(10)),
        (time(11), time(12)),
    ]


def test_free_intervals_drop_blocks_with_a_partial_overlap():
    assert free_intervals(_blocks((9, 10), (10, 11), (11, 12)), [(time(9, 30), time(10, 30))]) == [
        (time(11), time(12))
    ]


def test_free_intervals_do_not_join_over_a_lesson_in_the_break():
    """A room that changed building keeps lessons at hours that its grid does not have."""
    lesson = (time(11), time(12))

    assert free_intervals(_blocks((9, 10), (10, 11), (12, 13)), [lesson]) == [
        (time(9), time(11)),
        (time(12), time(13)),
    ]


def test_free_intervals_do_not_treat_touching_ends_as_an_overlap():
    assert free_intervals(_blocks((9, 10), (10, 11)), [(time(9), time(10))]) == [
        (time(10), time(11))
    ]
    assert free_intervals(_blocks((9, 10), (10, 11)), [(time(10), time(11))]) == [
        (time(9), time(10))
    ]


def test_a_room_rule_without_hours_closes_the_whole_day():
    rule = _rule(RuleKind.ROOM_RESERVED, audience=(RuleTarget(TargetKind.TEACHER, 3),))

    assert closed_hours(rule, date(2026, 9, 22)) == (frozenset({7}), None)


def test_a_room_rule_with_hours_closes_only_those_hours():
    rule = _rule(
        RuleKind.ROOM_RESERVED,
        start_time=time(9),
        end_time=time(10),
    )

    assert closed_hours(rule, date(2026, 9, 22)) == (frozenset({7}), (time(9), time(10)))


def test_a_reserved_room_with_an_audience_still_closes_the_room():
    for audience in (
        (RuleTarget(TargetKind.TEACHER, 3),),
        (RuleTarget(TargetKind.SUBJECT, 4),),
        (RuleTarget(TargetKind.CLASS, 5),),
        (RuleTarget(TargetKind.COURSE, 6),),
    ):
        rule = _rule(RuleKind.ROOM_RESERVED, audience=audience)
        assert closed_hours(rule, date(2026, 9, 22)) == (frozenset({7}), None)


def test_a_forbidden_room_closes_only_without_an_audience():
    assert closed_hours(_rule(RuleKind.ROOM_FORBIDDEN), date(2026, 9, 22)) == (
        frozenset({7}),
        None,
    )
    for audience in (
        (RuleTarget(TargetKind.TEACHER, 3),),
        (RuleTarget(TargetKind.SUBJECT, 4),),
        (RuleTarget(TargetKind.CLASS, 5),),
        (RuleTarget(TargetKind.COURSE, 6),),
        (RuleTarget(TargetKind.CLASS, 5, role=TargetRole.EXCEPT),),
    ):
        rule = _rule(RuleKind.ROOM_FORBIDDEN, audience=audience)
        assert closed_hours(rule, date(2026, 9, 22)) == (frozenset(), None)
    tech_only = _rule(RuleKind.ROOM_FORBIDDEN, params={"technological_only": True})
    assert closed_hours(tech_only, date(2026, 9, 22)) == (frozenset(), None)


def test_a_rule_out_of_force_on_the_alternate_week_closes_nothing():
    rule = _rule(
        RuleKind.ROOM_RESERVED,
        repeat_weeks=2,
        repeat_anchor=date(2026, 9, 7),
    )

    assert closed_hours(rule, date(2026, 9, 7)) == (frozenset({7}), None)
    assert closed_hours(rule, date(2026, 9, 14)) == (frozenset(), None)
