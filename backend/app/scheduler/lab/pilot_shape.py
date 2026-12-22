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
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, time
from math import ceil

from app.scheduler.domain.calendar import Period, normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    GridSlot,
    PlanningSnapshot,
    SchedulingStrategy,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.class_day_shape import ShortDay
from app.scheduler.domain.projection import ModuleRequirement
from app.scheduler.domain.rule_primitives import ClassHourRules, SchoolRuleSet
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


# Two-building pilot shape (F3-R34). Generic identifiers only: no real pilot data (I06).
BUILDING_ONE, BUILDING_TWO = 1, 2
CLASSES_IN_BUILDING_TWO = 2
BUILDING_ONE_STARTS = (
    time(9, 0),
    time(10, 10),
    time(11, 20),
    time(12, 30),
    time(13, 40),
    time(14, 50),
    time(16, 0),
    time(17, 10),
)
BUILDING_TWO_STARTS = (
    time(8, 30),
    time(9, 40),
    time(10, 50),
    time(12, 0),
    time(13, 10),
    time(14, 20),
    time(15, 30),
    time(16, 40),
)
TWO_BUILDING_SUBJECTS = tuple(range(1, 9))
TWO_BUILDING_SHARED_TEACHERS = 7
TWO_BUILDING_TRAVEL_MINUTES = 30
TWO_BUILDING_CLASSES_PER_TEACHER = 4
GYM_SUBJECTS = frozenset({4})
LAB_SUBJECTS_TWO_BUILDINGS = frozenset({6, 7, 8})
# Teaches in both buildings and marked availability in building one only.
_ONE_SIDE_MARKS_TEACHER = TWO_BUILDING_SHARED_TEACHERS + 1
PILOT_CLASS_HOURS = ClassHourRules(
    max_day_minutes=420,
    max_week_minutes=2100,
    short_day=ShortDay(180, 120, 180),
    lunch_turns=((BUILDING_ONE, ((750, 810), (810, 870))),),
)


@dataclass(frozen=True)
class BuildingsPilotShape:
    """The two-building pilot shape: 34 classes at 09:00 and 2 at 08:30."""

    snapshot: PlanningSnapshot
    periods: tuple[Period, ...]
    shared_teacher_ids: tuple[int, ...]


def _two_building_modules(subject: int) -> tuple[ModuleRequirement, ...]:
    """Six modules per subject: 1 050 hours per class per year (I08)."""
    return tuple(
        ModuleRequirement(
            module_id=module,
            sequence=module,
            required_minutes=21 * 60 if subject <= 6 and module == 1 else 22 * 60,
        )
        for module in range(1, 7)
    )


def _two_building_teacher(
    class_id: int,
    subject: int,
    *,
    building_one_classes: int,
    shared_teachers: int,
) -> int:
    if subject <= shared_teachers:
        if class_id > building_one_classes:
            return subject
        if (class_id - subject) % TWO_BUILDING_SHARED_TEACHERS == 0:
            return subject
    building = BUILDING_TWO if class_id > building_one_classes else BUILDING_ONE
    group = (class_id - 1) // TWO_BUILDING_CLASSES_PER_TEACHER
    return 1000 + subject * 100 + building * 10 + group


def _two_building_grid(
    days: tuple[date, ...],
    starts: tuple[time, ...],
    building_id: int,
) -> tuple[GridSlot, ...]:
    return tuple(
        dict.fromkeys(
            GridSlot(day.weekday(), start, time(start.hour + 1, start.minute), building_id)
            for day in days
            for start in starts
        )
    )


def _own_building_marks(
    assignments: tuple[Assignment, ...],
    class_building_ids: Mapping[int, int],
    periods: tuple[Period, ...],
) -> tuple[Unavailability, ...]:
    """Each teacher marked only the buildings where they teach; other cells are blank."""
    taught: dict[int, set[int]] = defaultdict(set)
    for assignment in assignments:
        taught[assignment.teacher_id].update(
            class_building_ids[class_id] for class_id in assignment.class_ids
        )
    return tuple(
        Unavailability(UnavailableResource.TEACHER, teacher_id, period)
        for teacher_id, buildings in sorted(taught.items())
        for period in periods
        if period.building_id not in buildings
    )


def build_buildings_pilot_shape(
    class_count: int = 36, *, class_hour_rules: bool = False
) -> BuildingsPilotShape:
    """Deterministic two-building pilot fixture with ~1 050 h per class (F3-R34).

    ``class_hour_rules`` switches on 7 h a day, 35 h a week, the short day and, in
    building one only, two lunch turns (Phase 4).
    """
    if class_count < 4:
        raise ValueError("A two-building pilot shape needs at least four classes.")
    building_one_classes = class_count - CLASSES_IN_BUILDING_TWO
    shared_teachers = min(TWO_BUILDING_SHARED_TEACHERS, building_one_classes)
    days = tuple(day for day in _school_days(YEAR_START, HARD_END) if not _blocked(day))
    window_days = sum(1 for day in days if day <= PREFERRED_END)
    room_hours = window_days * len(BUILDING_ONE_STARTS) * ROOM_PLANNING_SHARE
    class_building_ids = {
        class_id: BUILDING_TWO if class_id > building_one_classes else BUILDING_ONE
        for class_id in range(1, class_count + 1)
    }
    rooms_by_building: dict[int, dict[str, tuple[int, ...]]] = {}
    room_building: dict[int, int] = {}
    next_room = 1
    for building_id in (BUILDING_ONE, BUILDING_TWO):
        classes = [
            class_id for class_id, assigned in class_building_ids.items() if assigned == building_id
        ]
        count = len(classes)
        lab_count = max(1, ceil(count * 395 / room_hours))
        gym_count = max(1, ceil(count * 131 / room_hours))
        kinds = (
            ("normal", count),
            ("lab", lab_count),
            ("gym", gym_count),
        )
        for kind, amount in kinds:
            ids = tuple(range(next_room, next_room + amount))
            next_room += amount
            rooms_by_building.setdefault(building_id, {})[kind] = ids
            for room_id in ids:
                room_building[room_id] = building_id

    def rooms_for(class_id: int, subject: int) -> frozenset[int]:
        building_rooms = rooms_by_building[class_building_ids[class_id]]
        if subject in GYM_SUBJECTS:
            return frozenset(building_rooms["gym"])
        if subject in LAB_SUBJECTS_TWO_BUILDINGS:
            return frozenset(building_rooms["lab"])
        return frozenset(building_rooms["normal"])

    assignments = tuple(
        Assignment(
            assignment_id=class_id * 100 + subject,
            class_ids=(class_id,),
            subject_id=subject,
            teacher_id=_ONE_SIDE_MARKS_TEACHER
            if subject == TWO_BUILDING_SUBJECTS[-1] and class_id in (1, building_one_classes + 1)
            else _two_building_teacher(
                class_id,
                subject,
                building_one_classes=building_one_classes,
                shared_teachers=shared_teachers,
            ),
            eligible_room_ids=rooms_for(class_id, subject),
            modules=_two_building_modules(subject),
            needs_special_room=subject in GYM_SUBJECTS | LAB_SUBJECTS_TWO_BUILDINGS,
        )
        for class_id in range(1, class_count + 1)
        for subject in TWO_BUILDING_SUBJECTS
    )
    grid_slots = _two_building_grid(days, BUILDING_ONE_STARTS, BUILDING_ONE) + _two_building_grid(
        days, BUILDING_TWO_STARTS, BUILDING_TWO
    )
    periods = tuple(
        normalize_period(day, start, time(start.hour + 1, start.minute), TIMEZONE, building_id)
        for building_id, starts in (
            (BUILDING_ONE, BUILDING_ONE_STARTS),
            (BUILDING_TWO, BUILDING_TWO_STARTS),
        )
        for day in days
        for start in starts
    )
    snapshot = PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=YEAR_START,
        preferred_end_date=PREFERRED_END,
        hard_end_date=HARD_END,
        timezone_name=TIMEZONE,
        grid_slots=grid_slots,
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(
            day for day in _school_days(YEAR_START, HARD_END) if day.weekday() < 5 and _blocked(day)
        ),
        unavailable=(
            *_own_building_marks(assignments, class_building_ids, periods),
            *(
                Unavailability(UnavailableResource.TEACHER, _ONE_SIDE_MARKS_TEACHER, period)
                for period in periods
                if period.building_id == BUILDING_ONE
                and period.school_date.weekday() == 0
                and period.start_local == BUILDING_ONE_STARTS[0]
            ),
        ),
        school_rules=SchoolRuleSet.of((), PILOT_CLASS_HOURS) if class_hour_rules else None,
        class_building_ids=class_building_ids,
        room_building=room_building,
        building_grid={BUILDING_ONE: BUILDING_ONE, BUILDING_TWO: BUILDING_TWO},
        travel_minutes=TWO_BUILDING_TRAVEL_MINUTES,
    )
    return BuildingsPilotShape(
        snapshot,
        periods,
        (*range(1, shared_teachers + 1), _ONE_SIDE_MARKS_TEACHER),
    )
