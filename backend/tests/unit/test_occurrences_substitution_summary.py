from types import SimpleNamespace

from app.scheduler.infrastructure.occurrences import _substitution_summary


def _execution(identity: int, origin: str, assignment_id: int):
    return SimpleNamespace(id=identity, origin=origin, assignment_id=assignment_id)


def test_substitution_summary_aggregates_multiple_occurrences_and_skips_non_positive():
    executions = [
        _execution(1, "substitution:10:5", 100),
        _execution(2, "substitution:10:5", 101),
        _execution(3, "substitution:20:7", 200),
        _execution(4, "substitution:20:7", 200),
        _execution(5, "substitution:30:9", 300),
        _execution(6, "substitution:bad", 400),
        _execution(7, "substitution:40:x", 500),
        _execution(8, "substitution:50:4", 500),
        _execution(9, "substitution:50:4", 501),
        _execution(10, "substitution:60:11", 600),
    ]
    credits = {
        1: {1: 30},
        2: {1: -10, 2: 20},
        3: {3: 60},
        4: {3: -60},
        5: {4: -30},
        6: {5: 50},
        7: {6: 50},
        8: {7: 40},
        9: {7: -10},
        10: {},
    }

    result = _substitution_summary(executions, credits)

    assert result == {
        10: {"minutes": 40, "teacher_id": 5, "assignment_id": 101},
        50: {"minutes": 30, "teacher_id": 4, "assignment_id": 500},
    }
    assert list(result) == [10, 50]


def test_substitution_summary_requires_three_origin_parts_and_integer_tokens():
    executions = [
        _execution(1, "substitution:10:5:extra", 100),
        _execution(2, "substitution:10:", 101),
        _execution(3, "other:20:6", 102),
    ]
    credits = {1: {1: 30}, 2: {1: 30}, 3: {1: 30}}

    assert _substitution_summary(executions, credits) == {
        20: {"minutes": 30, "teacher_id": 6, "assignment_id": 102}
    }
