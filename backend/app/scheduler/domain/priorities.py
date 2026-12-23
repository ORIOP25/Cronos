"""Shared schedule-priority levels and weights."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

CRITERION_KEYS = (
    "finish_early",
    "teacher_gaps",
    "class_gaps",
    "teacher_single_lessons",
    "class_single_lessons",
    "teacher_preferences",
    "class_preferences",
    "class_same_room",
    "weekly_stability",
    "subject_pace",
    "update_stability",
    "subject_together",
)
DEFAULT_LEVELS = MappingProxyType(
    dict(zip(CRITERION_KEYS, (4, 2, 2, 2, 2, 3, 2, 2, 2, 3, 3, 2), strict=True))
)
# The school does not choose these. Finishing as early as possible leaves room to recover absences.
FIXED_LEVELS = MappingProxyType({"finish_early": 4})
SCHOOL_CRITERION_KEYS = tuple(key for key in CRITERION_KEYS if key not in FIXED_LEVELS)
SCHOOL_DEFAULT_LEVELS = MappingProxyType(
    {key: DEFAULT_LEVELS[key] for key in SCHOOL_CRITERION_KEYS}
)
PRIORITY_MULTIPLIERS = (0, 1, 2, 4, 8)
UNIT_COSTS = MappingProxyType(
    {
        **dict.fromkeys(CRITERION_KEYS, 4),
        "finish_early": 1,
        "teacher_gaps": 12,
        "teacher_single_lessons": 60,
        "class_single_lessons": 40,
        "teacher_preferences": 80,
        "class_preferences": 20,
        "weekly_stability": 8,
        "subject_pace": 80,
        # One moved lesson at "Muito importante" (4 x 4800) equals one hour of Evitar (4 x 80 x 60).
        "update_stability": 4800,
        # At level 2 one split (2 x 240) costs one class gap hour (2 x 4 x 60).
        "subject_together": 240,
    }
)
# One day past the preferred end: 600 moved lessons at equal levels (4 x 2 880 000 against 4 x 4 800).
LATE_DAY_COST = 2_880_000
# An empty hour in a fully booked calendar is not free, because the lesson must still be taught later.
SCARCITY_UNIT_COST = 32
# Fixed cost of one class and day on a shared lunch turn, below every priority at level 1.
LUNCH_TURN_BALANCE_COST = 1


@dataclass(frozen=True, init=False)
class PriorityWeights:
    """Validated immutable levels with named access for scheduler policies."""

    finish_early: int
    teacher_gaps: int
    class_gaps: int
    teacher_single_lessons: int
    class_single_lessons: int
    teacher_preferences: int
    class_preferences: int
    class_same_room: int
    weekly_stability: int
    subject_pace: int
    update_stability: int
    subject_together: int

    def __init__(self, levels: Mapping[str, int]):
        if not isinstance(levels, Mapping) or set(levels) != set(CRITERION_KEYS):
            raise ValueError("Priority levels must contain exactly the 12 known criteria.")
        if any(type(levels[key]) is not int or not 0 <= levels[key] <= 4 for key in CRITERION_KEYS):
            raise ValueError("Priority levels must be integers from 0 to 4.")
        for key in CRITERION_KEYS:
            object.__setattr__(self, key, levels[key])

    def to_dict(self) -> dict[str, int]:
        return {key: getattr(self, key) for key in CRITERION_KEYS}


# A school that never saved, or saved before the key existed, stays at Ignorar (I02).
LEGACY_SCHOOL_LEVELS = MappingProxyType({**SCHOOL_DEFAULT_LEVELS, "subject_together": 0})


def school_levels(levels: Mapping[str, int] | None = None) -> dict[str, int]:
    """The school's eleven levels in criterion order; a missing key reads Ignorar."""
    chosen = LEGACY_SCHOOL_LEVELS if levels is None else levels
    return {key: chosen.get(key, 0) for key in SCHOOL_CRITERION_KEYS}


def school_priority_weights(levels: Mapping[str, int] | None = None) -> PriorityWeights:
    """Engine weights from stored school levels. A stored finish_early is ignored."""
    return PriorityWeights({**DEFAULT_LEVELS, **school_levels(levels), **FIXED_LEVELS})


def fingerprint_levels(weights: PriorityWeights) -> dict[str, int]:
    """The engine levels in the readiness fingerprint; Ignorar stays out of the digest."""
    levels = weights.to_dict()
    if levels["subject_together"] == 0:
        levels.pop("subject_together")
    return levels


def validate_school_levels(levels: Mapping[str, int]) -> dict[str, int]:
    """Accept exactly the eleven school levels, each an integer from 0 to 4."""
    if not isinstance(levels, Mapping) or set(levels) != set(SCHOOL_CRITERION_KEYS):
        raise ValueError("School priority levels must contain exactly the 11 school criteria.")
    school_priority_weights(levels)  # Rejects values outside 0 to 4 and non-integers.
    return school_levels(levels)
