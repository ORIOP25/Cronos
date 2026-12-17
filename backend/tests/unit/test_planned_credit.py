"""Unit tests for the pure rule that counts past lessons of a school without lesson logs."""

from datetime import UTC, datetime, timedelta

import pytest

from app.scheduler.domain.demand import ModuleCredit
from app.scheduler.domain.planned_credit import (
    counts_automatically,
    credits_that_fit,
    substitution_counts_automatically,
)
from app.scheduler.domain.projection import ModuleRequirement

ENDS_AT = datetime(2026, 10, 5, 10, 50, tzinfo=UTC)
AFTER = ENDS_AT + timedelta(hours=1)
M1, M2 = 11, 12


def _counts(*, logs_enabled=False, now_utc=AFTER, log_status=None) -> bool:
    return counts_automatically(
        logs_enabled=logs_enabled, now_utc=now_utc, ends_at=ENDS_AT, log_status=log_status
    )


def test_a_school_with_lesson_logs_never_counts_automatically():
    assert _counts(logs_enabled=True) is False


@pytest.mark.parametrize(
    ("now_utc", "expected"),
    (
        (ENDS_AT - timedelta(seconds=1), False),
        (ENDS_AT, True),
        (ENDS_AT + timedelta(days=30), True),
    ),
)
def test_a_lesson_counts_from_its_end_instant(now_utc, expected):
    assert _counts(now_utc=now_utc) is expected


@pytest.mark.parametrize(
    ("log_status", "expected"),
    (
        (None, True),
        ("REJECTED", True),
        ("COMPLETED", False),
        ("SUBMITTED", False),
        ("OCCURRENCE", False),
        ("REVOKED", True),
    ),
)
def test_only_a_lesson_without_log_or_with_a_rejected_or_cancelled_log_counts(log_status, expected):
    assert _counts(log_status=log_status) is expected


def _fit(modules, completed, slices, late_room=None):
    return credits_that_fit(
        tuple(ModuleRequirement(*module) for module in modules),
        completed,
        tuple(ModuleCredit(*slice_) for slice_ in slices),
        late_room or {},
    )


def test_the_slices_are_kept_when_the_module_has_room():
    assert _fit([(M1, 1, 100)], {M1: 40}, [(M1, 60)]) == (ModuleCredit(M1, 60),)


def test_a_lesson_that_fits_in_nothing_earns_no_minutes():
    assert _fit([(M1, 1, 60)], {M1: 60}, [(M1, 60)]) == ()


def test_a_lesson_that_partly_fits_earns_only_what_fits():
    assert _fit([(M1, 1, 60)], {M1: 30}, [(M1, 60)]) == (ModuleCredit(M1, 30),)


def test_a_full_module_moves_the_lesson_to_the_next_module():
    modules = [(M1, 1, 60), (M2, 2, 60)]

    assert _fit(modules, {M1: 60, M2: 0}, [(M1, 60)]) == (ModuleCredit(M2, 60),)


def test_the_credit_is_split_over_the_modules_that_have_room():
    modules = [(M1, 1, 60), (M2, 2, 60)]

    assert _fit(modules, {M1: 30, M2: 0}, [(M1, 60)]) == (
        ModuleCredit(M1, 30),
        ModuleCredit(M2, 30),
    )


def test_a_module_the_teacher_no_longer_owns_still_takes_the_lesson_while_the_class_has_room():
    assert _fit([], {}, [(M1, 60)], late_room={M1: 90}) == (ModuleCredit(M1, 60),)
    assert _fit([], {}, [(M1, 60)], late_room={M1: 40}) == (ModuleCredit(M1, 40),)


def test_what_a_former_module_cannot_take_goes_to_the_modules_the_teacher_owns():
    modules = [(M2, 1, 100)]

    assert _fit(modules, {M2: 0}, [(M1, 60)], late_room={M1: 40}) == (
        ModuleCredit(M1, 40),
        ModuleCredit(M2, 20),
    )

    assert _fit([], {}, [(M1, 60)], late_room={M1: 40}) == ()


@pytest.mark.parametrize(
    ("logs_enabled", "now_utc", "log_status", "expected"),
    (
        (False, AFTER, None, True),
        (False, AFTER, "PENDING", True),
        (False, AFTER, "REJECTED", True),
        (False, AFTER, "SUBMITTED", False),
        (False, AFTER, "COMPLETED", False),
        (False, ENDS_AT - timedelta(seconds=1), None, False),
        (True, AFTER, None, False),
    ),
)
def test_a_planned_substitution_counts_once_its_hour_passes_in_a_school_without_logs(
    logs_enabled, now_utc, log_status, expected
):
    assert (
        substitution_counts_automatically(
            logs_enabled=logs_enabled, now_utc=now_utc, ends_at=ENDS_AT, log_status=log_status
        )
        is expected
    )
