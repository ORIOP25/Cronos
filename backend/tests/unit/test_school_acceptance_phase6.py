"""Unit tests for the Phase 6 local school acceptance helpers (Func. 4d)."""

from datetime import date, time

import pytest

from scripts import school_acceptance as core
from scripts import school_acceptance_phase6 as p6

DAY = date(2027, 1, 11)
CUTOFF = date(2027, 2, 7)


def _lesson(
    lesson_id: int,
    day: date = DAY,
    *,
    stable_key: str | None = None,
    start: time = time(9, 0),
    end: time = time(10, 0),
    room_id: int | None = 1,
    teacher_id: int | None = 2,
    assignment_id: int = 3,
) -> dict:
    return {
        "lesson_id": lesson_id,
        "stable_key": stable_key if stable_key is not None else str(lesson_id),
        "school_date": day,
        "start_time": start,
        "end_time": end,
        "room_id": room_id,
        "teacher_id": teacher_id,
        "assignment_id": assignment_id,
    }


def test_published_period_diff_ignores_after_cutoff_and_identical_rows():
    before = [_lesson(1, DAY, stable_key="101"), _lesson(2, date(2027, 2, 10), stable_key="102")]
    # New version assigns brand-new DB lesson_id values while keeping stable_key.
    after = [_lesson(501, DAY, stable_key="101"), _lesson(502, date(2027, 2, 11), stable_key="102")]

    assert p6.published_period_diff(before, after, published_until=CUTOFF) == []


def test_published_period_diff_detects_removed_moved_room_and_teacher_changes():
    before = [
        _lesson(1, DAY),
        _lesson(2, DAY, room_id=1),
        _lesson(3, DAY, teacher_id=2),
        _lesson(4, DAY, start=time(9, 0), end=time(10, 0)),
    ]
    after = [
        _lesson(2, DAY, room_id=9),
        _lesson(3, DAY, teacher_id=8),
        _lesson(4, DAY, start=time(11, 0), end=time(12, 0)),
    ]

    diffs = p6.published_period_diff(before, after, published_until=CUTOFF)
    assert [row["lesson_id"] for row in diffs] == [1, 2, 3, 4]
    assert [row["kind"] for row in diffs] == [
        "REMOVED",
        "ROOM_CHANGED",
        "TEACHER_CHANGED",
        "MOVED",
    ]


def test_unexplained_published_changes_reports_missing_proposal_entries():
    diffs = [
        {"lesson_id": 501, "stable_key": "101", "kind": "REMOVED"},
        {"lesson_id": 502, "stable_key": "102", "kind": "ROOM_CHANGED"},
    ]
    explained = [{"lesson_id": 101, "reason_code": "TEACHER_UNAVAILABLE"}]

    assert p6.unexplained_published_changes(diffs, explained) == [
        {"lesson_id": 502, "stable_key": "102", "kind": "ROOM_CHANGED"}
    ]
    assert (
        p6.unexplained_published_changes(
            diffs, [*explained, {"lesson_id": 102, "reason_code": "ROOM_UNAVAILABLE"}]
        )
        == []
    )
    # DB primary key colliding with another lesson's stable_key must NOT hide an unexplained diff.
    collision = [{"lesson_id": 101, "stable_key": "999", "kind": "REMOVED"}]
    assert p6.unexplained_published_changes(collision, explained) == collision


def test_check_phase6_limits_flags_slow_operations():
    assert p6.over_phase6_limit({"publish": 1.2}) == {}
    assert p6.over_phase6_limit({"publish": 2.4, "pdf_export": 11.0}) == {
        "publish": 2.4,
        "pdf_export": 11.0,
    }


def test_parse_args_accepts_phase_6_with_phase4_choices(tmp_path):
    choices = tmp_path / "choices.json"
    choices.write_text("{}", encoding="utf-8")
    parsed = core.parse_args(
        ["--handover-dir", str(tmp_path), "--phase", "6", "--phase4-choices", str(choices)]
    )
    assert parsed.phase == 6


def test_parse_args_rejects_phase_6_without_phase4_choices(tmp_path):
    with pytest.raises(SystemExit):
        core.parse_args(["--handover-dir", str(tmp_path), "--phase", "6"])
