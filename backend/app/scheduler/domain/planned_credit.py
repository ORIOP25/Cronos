"""Pure rule for counting the past lessons of a school that keeps no lesson logs.

F1-D26 and F1-D27: with lesson logs off, a lesson counts as given once its end
passes, unless somebody reported an absence. W11: it counts only what still fits
in the class's modules.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from app.scheduler.domain.demand import ModuleCredit, frontier_credit
from app.scheduler.domain.lesson_time import execution_allowed
from app.scheduler.domain.projection import ModuleRequirement

# No log yet, a teacher submission the administrator rejected (F1-D32), or an absence
# the direction cancelled (F1-D28: it no longer exists). Any other log already counts,
# waits for a decision, or is an absence.
COUNTABLE_LOG_STATUSES = (None, "REJECTED", "REVOKED")
# The log of a substitute block has its own states; only these still wait to be counted.
COUNTABLE_BLOCK_LOG_STATUSES = (None, "PENDING", "REJECTED")


def counts_automatically(
    *, logs_enabled: bool, now_utc: datetime, ends_at: datetime, log_status: str | None
) -> bool:
    """Whether a lesson of the published timetable counts as given on its own."""
    return (
        not logs_enabled
        and execution_allowed(now_utc, ends_at)
        and log_status in COUNTABLE_LOG_STATUSES
    )


def substitution_counts_automatically(
    *, logs_enabled: bool, now_utc: datetime, ends_at: datetime, log_status: str | None
) -> bool:
    """Whether a planned substitute lesson counts on its own once the lesson hour passes (F1-R27)."""
    return (
        not logs_enabled
        and execution_allowed(now_utc, ends_at)
        and log_status in COUNTABLE_BLOCK_LOG_STATUSES
    )


@dataclass(frozen=True)
class TakenBack:
    """The last time a lesson lost its credit, and what it lost."""

    moment: datetime
    credits: tuple[ModuleCredit, ...]


@dataclass(frozen=True)
class HandSetHours:
    """When a person last wrote the hours of each module of a class by hand.

    The number is the true total up to that moment: a lesson that ended before it is
    already in it, with or without a log, and adds nothing later.
    """

    set_at: Mapping[tuple[int, int], datetime] = field(default_factory=dict)
    # By the key of the lesson and the class. A lesson counted in the total and taken back
    # afterwards is no longer in it.
    taken_back: Mapping[tuple[str, int], TakenBack] = field(default_factory=dict)

    def left_to_add(
        self, class_id: int, module_ids: Iterable[int], ends_at: datetime, key: str
    ) -> tuple[ModuleCredit, ...] | None:
        """What a lesson may still add to a class: ``None`` when no written number limits it.

        Nothing when the total holds it, and what it lost when it was taken back since.
        """
        moments = [
            self.set_at[class_id, module_id]
            for module_id in module_ids
            if (class_id, module_id) in self.set_at
        ]
        if not moments or ends_at > max(moments):
            return None
        taken = self.taken_back.get((key, class_id))
        return () if taken is None or taken.moment <= max(moments) else taken.credits

    def lesson_left_to_add(
        self,
        class_id: int,
        modules: Sequence[ModuleRequirement],
        completed: Mapping[int, int],
        slices: Sequence[ModuleCredit],
        late_room: Mapping[int, int],
        ends_at: datetime,
        key: str,
    ) -> tuple[ModuleCredit, ...] | None:
        """``left_to_add`` for a published lesson: its modules, and the next when one is full."""
        if not self.set_at:
            return None
        credits = credits_that_fit(modules, completed, slices, late_room)
        return self.left_to_add(
            class_id, {row.module_id for row in (*slices, *credits)}, ends_at, key
        )


def _slices_fit(
    modules: Mapping[int, int],
    completed: Mapping[int, int],
    slices: Sequence[ModuleCredit],
    late_room: Mapping[int, int],
) -> bool:
    used: dict[int, int] = defaultdict(int)
    for row in slices:
        used[row.module_id] += row.minutes
        if row.module_id in late_room:
            if used[row.module_id] > late_room[row.module_id]:
                return False
        elif (
            row.module_id not in modules
            or completed.get(row.module_id, 0) + used[row.module_id] > modules[row.module_id]
        ):
            return False
    return True


def credits_that_fit(
    modules: Sequence[ModuleRequirement],
    completed: Mapping[int, int],
    slices: Sequence[ModuleCredit],
    late_room: Mapping[int, int],
) -> tuple[ModuleCredit, ...]:
    """The credit of one lesson: its slices while they fit, else what the modules can still take.

    ``late_room`` is the room a module still has for a lesson planned for its former
    owner (W07). Each slice takes what its own module (late or owned) still holds; the
    rest goes to the owned modules in sequence. A lesson nothing can take earns nothing.
    """
    required = {module.module_id: module.required_minutes for module in modules}
    if _slices_fit(required, completed, slices, late_room):
        return tuple(slices)
    room = {
        **{
            module_id: max(0, minutes - completed.get(module_id, 0))
            for module_id, minutes in required.items()
        },
        **late_room,
    }
    taken: dict[int, int] = defaultdict(int)
    remainder = 0
    for row in slices:
        fit = min(row.minutes, room.get(row.module_id, 0))
        if fit:
            taken[row.module_id] += fit
            room[row.module_id] -= fit
        remainder += row.minutes - fit
    owned_after = {
        module_id: completed.get(module_id, 0) + taken.get(module_id, 0) for module_id in required
    }
    free = sum(max(0, minutes - owned_after[module_id]) for module_id, minutes in required.items())
    remainder = min(remainder, free)
    return (
        *(ModuleCredit(module_id, minutes) for module_id, minutes in taken.items()),
        *(frontier_credit(modules, owned_after, remainder) if remainder > 0 else ()),
    )
