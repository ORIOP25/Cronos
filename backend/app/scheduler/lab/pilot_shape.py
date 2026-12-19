"""A school with the shape of the pilot school, scaled by its number of classes (F2-R15).

At 36 classes: 6 pairs of classes with 2 or 3 joint subjects, several teachers per
subject, some class-subjects split between two teachers, and the real annual load:
ordinary classes carry about 960 hours and 9 classes carry 1 064 hours, more than the
8 lessons a day of the grid give a class before the preferred end date (1 048 hours, so
the aggregate capacity check proves the deficit), yet they fit before the hard end date
(1 200 hours). There is no lunch rule: it would cap a class at 7 lessons a day and leave
no room to finish by the hard end date. The year starts on 2 November 2026, prefers to
end on 4 June 2027 and may not pass 2 July. Smaller schools keep the same proportions, with at least one joint pair and one overloaded class. Every value is
derived from indexes, so no real data lives here and the school is the same on every run.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, time
from math import ceil

from app.scheduler.domain.calendar import Period, normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    PlanningSnapshot,
    SchedulingStrategy,
    UnavailableResource,
)
from app.scheduler.domain.projection import ModuleRequirement
from app.scheduler.domain.teaching_units import (
    AssignmentPlan,
    JointGroupPlan,
    build_teaching_units,
)
from app.scheduler.lab.realistic_pilot import (
    ROOM_PLANNING_SHARE,
    SLOT_STARTS,
    _block,
    _grid,
)
from app.scheduler.lab.typology import TIMEZONE, _blocked, _school_days

YEAR_START = date(2026, 11, 2)
PREFERRED_END = date(2027, 6, 4)
HARD_END = date(2027, 7, 2)

# Subjects 1-3 can be joint, 4 is physical education (gym), 6-8 are technical (labs).
SUBJECTS = range(1, 9)
GYM_SUBJECT = 4
LAB_SUBJECTS = (6, 7, 8)
CLASSES_PER_TEACHER = 4
SPLIT_EVERY = 3  # about a third of the class-subjects have two teachers
MODULES_ORDINARY, MODULES_OVERLOADED = 6, 7
LOW_HOURS_ORDINARY, LOW_HOURS_OVERLOADED = 17, 16


@dataclass(frozen=True)
class PilotShape:
    snapshot: PlanningSnapshot
    periods: tuple[Period, ...]
    joint_pairs: tuple[tuple[int, ...], ...]
    overloaded_class_ids: tuple[int, ...]


def _modules(subject: int, group: int, overloaded: bool) -> tuple[ModuleRequirement, ...]:
    count = MODULES_OVERLOADED if overloaded else MODULES_ORDINARY
    low = LOW_HOURS_OVERLOADED if overloaded else LOW_HOURS_ORDINARY
    return tuple(
        ModuleRequirement(module, module, (low + (subject * 3 + group + module) % 7) * 60)
        for module in range(1, count + 1)
    )


def _joint_subjects(pair: int) -> range:
    """Pairs alternate between 2 and 3 joint subjects, always the first ones."""
    return range(1, 3 + pair % 2)


def build_pilot_shape(class_count: int = 36) -> PilotShape:
    if class_count < 6:
        raise ValueError("A pilot-shaped school needs at least six classes.")
    pairs = class_count // 6
    overloaded = tuple(range(class_count - class_count // 4 + 1, class_count + 1))
    teachers_per_subject = ceil(class_count / CLASSES_PER_TEACHER)

    days = tuple(day for day in _school_days(YEAR_START, HARD_END) if not _blocked(day))
    periods = tuple(
        normalize_period(day, start, time(start.hour + 1, start.minute), TIMEZONE)
        for day in days
        for start in SLOT_STARTS
    )

    def teacher(subject: int, class_id: int, part: int) -> int:
        block = (class_id - 1) // CLASSES_PER_TEACHER
        return subject * 100 + 1 + (block + part) % teachers_per_subject

    plans: list[AssignmentPlan] = []
    groups: list[JointGroupPlan] = []
    joint_pairs = tuple((2 * pair + 1, 2 * pair + 2) for pair in range(pairs))
    # Joint modules are built as ordinary ones below, so no pair may be overloaded.
    assert 2 * pairs < overloaded[0]
    for class_id in range(1, class_count + 1):
        pair = (class_id - 1) // 2
        joint = _joint_subjects(pair) if pair < pairs else ()
        for subject in SUBJECTS:
            modules = _modules(subject, pair, class_id in overloaded)
            split = subject not in joint and (class_id + subject) % SPLIT_EVERY == 0
            cut = ceil(len(modules) / 2) if split else len(modules)
            for part, rows in enumerate((modules[:cut], modules[cut:])):
                if rows:
                    plans.append(
                        AssignmentPlan(
                            assignment_id=class_id * 100 + subject * 10 + part,
                            class_id=class_id,
                            subject_id=subject,
                            teacher_id=teacher(subject, class_id, part),
                            student_count=20 + class_id % 9,
                            modules=rows,
                            executed_minutes={},
                        )
                    )
    for group_id, (subject, (first, second)) in enumerate(
        ((s, p) for p in joint_pairs for s in _joint_subjects((p[0] - 1) // 2)), start=1
    ):
        members = tuple(class_id * 100 + subject * 10 for class_id in (first, second))
        groups.append(
            JointGroupPlan(
                group_id=group_id,
                subject_id=subject,
                member_assignment_ids=members,
                module_ids=tuple(
                    module.module_id for module in _modules(subject, (first - 1) // 2, False)
                ),
            )
        )
    unit_plan = build_teaching_units(plans, groups, set())

    # Rooms: one classroom per class, then labs and gyms sized to the preferred window.
    window_days = sum(1 for day in days if day <= PREFERRED_END)
    room_hours = window_days * len(SLOT_STARTS) * ROOM_PLANNING_SHARE
    demand = defaultdict(int)
    for plan in plans:
        if plan.subject_id in LAB_SUBJECTS or plan.subject_id == GYM_SUBJECT:
            kind = "lab" if plan.subject_id in LAB_SUBJECTS else "gym"
            demand[kind] += sum(m.required_minutes for m in plan.modules) // 60
    labs = tuple(range(class_count + 1, class_count + 1 + max(1, ceil(demand["lab"] / room_hours))))
    gyms = tuple(range(labs[-1] + 1, labs[-1] + 1 + max(1, ceil(demand["gym"] / room_hours))))

    def rooms(unit) -> frozenset[int]:
        if unit.subject_id in LAB_SUBJECTS:
            return frozenset(labs)
        if unit.subject_id == GYM_SUBJECT:
            return frozenset(gyms)
        return frozenset(unit.class_ids)

    assignments = tuple(
        Assignment(
            assignment_id=unit.unit_id,
            class_ids=unit.class_ids,
            subject_id=unit.subject_id,
            teacher_id=unit.teacher_id,
            eligible_room_ids=rooms(unit),
            modules=unit.modules,
            needs_special_room=unit.subject_id in (*LAB_SUBJECTS, GYM_SUBJECT),
        )
        for unit in unit_plan.units
    )
    # One teacher in eight is impossible one day a week.
    unavailable = tuple(
        _block(UnavailableResource.TEACHER, teacher_id, day, time(9), time(18))
        for position, teacher_id in enumerate(sorted({a.teacher_id for a in assignments}))
        if position % 8 == 2
        for day in days
        if day.weekday() == (position // 8) % 5
    )
    snapshot = PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=YEAR_START,
        preferred_end_date=PREFERRED_END,
        hard_end_date=HARD_END,
        timezone_name=TIMEZONE,
        grid_slots=_grid(days),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(
            day for day in _school_days(YEAR_START, HARD_END) if day.weekday() < 5 and _blocked(day)
        ),
        unavailable=unavailable,
        precedences=unit_plan.precedences,
    )
    return PilotShape(snapshot, periods, joint_pairs, overloaded)
