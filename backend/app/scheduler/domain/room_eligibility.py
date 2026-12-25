"""Pure room eligibility: which rooms of the required type can host a class of a size."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class RoomEligibilityReason(StrEnum):
    NO_ROOM_OF_TYPE = "NO_ROOM_OF_TYPE"
    INSUFFICIENT_CAPACITY = "INSUFFICIENT_CAPACITY"
    SPECIFIC_ROOM_RESTRICTION = "SPECIFIC_ROOM_RESTRICTION"


@dataclass(frozen=True)
class RoomEligibility:
    """Which rooms of the required type can host a class of the given size."""

    eligible_room_ids: frozenset[int]
    max_available_capacity: int | None
    reason: RoomEligibilityReason | None


def assess_room_eligibility(
    rooms: Sequence[tuple[int, Any, int]],
    *,
    required_room_type: Any,
    required_capacity: int,
    home_room_ids: Iterable[int] = (),
    subject_is_normal: bool = False,
) -> RoomEligibility:
    """Classify room compatibility for one class/subject pair (or joint unit).

    ``rooms`` holds ``(id, type, capacity)`` values loaded by infrastructure.
    ``home_room_ids`` are the home rooms of the unit's classes; a Normal subject
    may use them whatever their type (D12). Every candidate must seat
    ``required_capacity``, so a joint unit uses a home room only when it fits
    everyone (D06).
    """
    required = _value(required_room_type)
    homes = frozenset(home_room_ids)
    candidates = [
        (room_id, capacity)
        for room_id, room_type, capacity in rooms
        if _value(room_type) == required or (subject_is_normal and room_id in homes)
    ]
    if not candidates:
        return RoomEligibility(frozenset(), None, RoomEligibilityReason.NO_ROOM_OF_TYPE)

    max_capacity = max(capacity for _room_id, capacity in candidates)
    eligible = frozenset(
        room_id for room_id, capacity in candidates if capacity >= required_capacity
    )
    if not eligible:
        return RoomEligibility(
            frozenset(), max_capacity, RoomEligibilityReason.INSUFFICIENT_CAPACITY
        )
    return RoomEligibility(eligible, max_capacity, None)


def _value(value: Any) -> str:
    return str(getattr(value, "value", value))
