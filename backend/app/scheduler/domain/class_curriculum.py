"""Requirements per teacher for the modules of one class subject.

A class can give each module of a subject its own teacher, hours and order. Every
teacher has one assignment, so the modules of the class subject are shared out
between the assignments. The effective values arrive already resolved: an empty
value in the class inherited the subject link or the catalogue before it got here.

The new owner of a module plans the hours of the class that earlier teachers did
not give. A former teacher keeps a closed requirement, so the ledger stays
replayable; the planning view closes it at the minutes it gave.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence, Set
from dataclasses import dataclass


@dataclass(frozen=True)
class ClassModule:
    """One catalogue module of a class subject, with the values of that class."""

    module_id: int
    teacher_id: int | None
    required_minutes: int
    order: int
    selected: bool

    @property
    def sequence(self) -> int:
        return self.order + 1


@dataclass(frozen=True)
class ClassRequirement:
    module_id: int
    sequence: int
    required_minutes: int
    planned: bool


def own_orders_are_valid(orders: Sequence[int | None]) -> bool:
    """The own order of a class goes on every selected module of the subject or on none (W18).

    An order given to some modules only would mix with the catalogue order and repeat
    positions, so the orders must be all empty or all set and different.
    """
    given = [order for order in orders if order is not None]
    return not given or (len(given) == len(orders) and len(set(given)) == len(given))


def orders_for_added_modules(
    kept_orders: Sequence[int | None], added_module_ids: Sequence[int]
) -> dict[int, int]:
    """The own order of modules ticked in a class that already has its own order.

    The class keeps the order of the modules it had, and the new ones go after them.
    A class without a complete own order keeps the catalogue order for the new modules.
    """
    if not kept_orders or any(order is None for order in kept_orders):
        return {}
    first = max(kept_orders) + 1
    return {module_id: first + offset for offset, module_id in enumerate(added_module_ids)}


def replacement_teacher(
    modules: Sequence[ClassModule], assignment_teachers: Collection[int]
) -> int | None:
    """The teacher that takes over the only assignment of a class subject.

    When the class subject has one assignment and every selected module now belongs to
    one other teacher, the assignment moves to that teacher, with its history.
    """
    owners = {module.teacher_id for module in modules if module.selected and module.teacher_id}
    if len(assignment_teachers) != 1 or len(owners) != 1 or owners & set(assignment_teachers):
        return None
    return next(iter(owners))


def requirements_by_teacher(
    modules: Sequence[ClassModule],
    given: Mapping[int, Mapping[int, int]],
    credited: Mapping[int, Set[int]],
) -> dict[int, tuple[ClassRequirement, ...]]:
    """Requirements of every teacher that owns, or earlier credited, a module.

    ``given[teacher][module]`` is the net minutes that teacher gave and
    ``credited[teacher]`` the modules the teacher ever received credit for.
    """
    rows: dict[int, dict[int, ClassRequirement]] = defaultdict(dict)
    for module in modules:
        owner = module.teacher_id if module.selected else None
        for teacher_id in sorted(_credited_teachers(module, credited)):
            if teacher_id != owner:
                rows[teacher_id][module.module_id] = _closed(module)
        if owner is None:
            continue
        minutes = module.required_minutes - sum(
            by_module.get(module.module_id, 0)
            for teacher_id, by_module in given.items()
            if teacher_id != owner
        )
        if minutes > 0:
            rows[owner][module.module_id] = ClassRequirement(
                module.module_id, module.sequence, minutes, True
            )
        elif module.module_id in credited.get(owner, ()):
            rows[owner][module.module_id] = _closed(module)
    return {teacher_id: _unique_sequences(by_module) for teacher_id, by_module in rows.items()}


def _credited_teachers(module: ClassModule, credited: Mapping[int, Set[int]]) -> set[int]:
    return {teacher_id for teacher_id, ids in credited.items() if module.module_id in ids}


def _closed(module: ClassModule) -> ClassRequirement:
    return ClassRequirement(module.module_id, module.sequence, module.required_minutes, False)


def _unique_sequences(by_module: Mapping[int, ClassRequirement]) -> tuple[ClassRequirement, ...]:
    """A closed row moves to a free sequence when it meets a class order."""
    planned = [row for row in by_module.values() if row.planned]
    taken = {row.sequence for row in planned}
    free = max((row.sequence for row in by_module.values()), default=0)
    unique = list(planned)
    for row in sorted((row for row in by_module.values() if not row.planned), key=_closed_key):
        if row.sequence in taken:
            free += 1
            row = ClassRequirement(row.module_id, free, row.required_minutes, False)
        taken.add(row.sequence)
        unique.append(row)
    return tuple(sorted(unique, key=lambda row: (row.sequence, row.module_id)))


def _closed_key(row: ClassRequirement) -> tuple[int, int]:
    return row.sequence, row.module_id
