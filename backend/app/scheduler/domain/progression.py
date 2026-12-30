"""Pure progression rules for the active school year (F2-D18..D25, W12, W15).

This module computes, per class, subject, module and teacher, how many minutes
of the year are required, given and still to give, the required weekly pace,
the school days left and the risk of not finishing within the year's deadlines.
It owns no database, framework or I/O: the service loads the school state and
passes pure values here.

Formulas
--------
* A class school day is a grid weekday between ``max(today, start_date)`` and
  the window end, not school-blocked, not blocked for that class (for example
  an FCT internship flow) and with at least one timeslot that is not IMPOSSIBLE
  for the class. A joint unit uses the intersection of its member classes'
  school days.
* ``school_days_left`` and pace use the class's effective window: its
  authorized hard end when the class may go past the preferred end, otherwise
  its preferred end. ``weeks_left = school_days_left / 5`` and
  ``required_weekly_hours = (remaining_minutes / 60) / weeks_left``. A class
  with hours to give and zero school days in the hard window reports
  ``no_school_days`` and a null pace, never a division by zero
  (F2-D20/F2-R11); an empty class window with hard school days left keeps a
  null pace but can still fit by the hard end.
* Class capacity is the minutes of the weekly grid timeslots on the class's
  school days in a window, minus the slots marked IMPOSSIBLE for the class.
* Teacher capacity compares the teacher's total remaining demand across all
  their classes (joint units counted once) with the teacher's slots in the
  window over the union of their classes' school days, minus slots marked
  IMPOSSIBLE for the teacher or for every class present on that day.
* Risk (F2-D22/W15): ``DOES_NOT_FIT`` when a remaining module has no active
  teacher, the class has hours to give and zero hard school days, a published
  version left unplaced minutes for an authorized class, or the class or a
  teacher capacity until the hard end date is below the remaining demand;
  ``NEEDS_EXTENSION`` when the preferred capacity is short but the hard
  capacity fits; otherwise ``ON_TRACK``. A class never counts more free
  hours than its day and week limits. Pace above the school's week limit (35 h
  without one, and always 35 h for a teacher) only sets
  ``above_35_hours`` and never changes the risk (F2-D21/W12).
* A teacher sums their unique units: a joint module shared by several classes
  with the same teacher counts once (F2-D25/F2-R21). A joint unit's required
  pace uses the intersection of its member classes' school days.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date

from app.scheduler.domain.calendar import grid_dates

RISK_DOES_NOT_FIT = "DOES_NOT_FIT"
RISK_NEEDS_EXTENSION = "NEEDS_EXTENSION"
RISK_ON_TRACK = "ON_TRACK"

CAUSE_MODULE_WITHOUT_TEACHER = "MODULE_WITHOUT_TEACHER"
CAUSE_NO_SCHOOL_DAYS = "NO_SCHOOL_DAYS"
CAUSE_CLASS_WITHOUT_FREE_HOURS = "CLASS_WITHOUT_FREE_HOURS"
CAUSE_TEACHER_WITHOUT_FREE_HOURS = "TEACHER_WITHOUT_FREE_HOURS"

ABOVE_35_HOURS = 35.0
_RISK_ORDER = {
    RISK_DOES_NOT_FIT: 0,
    RISK_NEEDS_EXTENSION: 1,
    RISK_ON_TRACK: 2,
}

_DaysCache = dict[tuple[tuple[int, ...], date], tuple[date, ...]]


@dataclass(frozen=True)
class Slot:
    """One weekly grid block of the school."""

    slot_id: int
    weekday: int
    minutes: int

    def __post_init__(self) -> None:
        if type(self.slot_id) is not int or type(self.minutes) is not int or self.minutes <= 0:
            raise ValueError("A slot needs a positive integer duration.")
        if type(self.weekday) is not int or not 0 <= self.weekday <= 6:
            raise ValueError("A slot weekday must be between 0 and 6.")


@dataclass(frozen=True)
class TeacherRef:
    teacher_id: int
    name: str
    active: bool


@dataclass(frozen=True)
class ModuleInput:
    module_id: int
    name: str
    order: int
    teacher_id: int | None
    required_minutes: int
    executed_minutes: int = 0
    scheduled_minutes: int = 0
    unplaced_minutes: int = 0
    joint_unit_key: str | None = None
    joint_class_ids: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        if self.required_minutes < 0 or self.executed_minutes < 0:
            raise ValueError("Module minutes must be nonnegative.")
        if self.scheduled_minutes < 0 or self.unplaced_minutes < 0:
            raise ValueError("Scheduled and unplaced minutes must be nonnegative.")


@dataclass(frozen=True)
class SubjectInput:
    subject_id: int
    name: str
    modules: tuple[ModuleInput, ...]


@dataclass(frozen=True)
class ClassInput:
    class_id: int
    name: str
    course_id: int
    subjects: tuple[SubjectInput, ...] = ()
    deadline_authorized: bool = False


@dataclass(frozen=True)
class ProgressionCalendar:
    today: date
    start_date: date
    preferred_end_date: date
    hard_end_date: date
    slots: tuple[Slot, ...]
    blocked_dates: frozenset[date] = field(default_factory=frozenset)
    class_blocked_dates: Mapping[int, frozenset[date]] = field(default_factory=dict)
    class_impossible_slots: Mapping[int, frozenset[int]] = field(default_factory=dict)
    teacher_impossible_slots: Mapping[int, frozenset[int]] = field(default_factory=dict)
    # The full impossible set of one date, where school rules make it differ from the week.
    class_dated_slots: Mapping[tuple[int, date], frozenset[int]] = field(default_factory=dict)
    teacher_dated_slots: Mapping[tuple[int, date], frozenset[int]] = field(default_factory=dict)
    # School limits on the lessons of one class; ``None`` means no limit (F4-D01).
    class_max_day_minutes: int | None = None
    class_max_week_minutes: int | None = None
    # Minutes of each class already given in the ISO week of ``today``.
    class_week_given_minutes: Mapping[int, int] = field(default_factory=dict)

    def class_impossible_on(self, class_id: int, day: date) -> frozenset[int]:
        weekly = self.class_impossible_slots.get(class_id, frozenset())
        return self.class_dated_slots.get((class_id, day), weekly)

    def teacher_impossible_on(self, teacher_id: int, day: date) -> frozenset[int]:
        weekly = self.teacher_impossible_slots.get(teacher_id, frozenset())
        return self.teacher_dated_slots.get((teacher_id, day), weekly)


@dataclass(frozen=True)
class ProgressionInput:
    calendar: ProgressionCalendar
    teachers: Mapping[int, TeacherRef]
    classes: tuple[ClassInput, ...]
    has_published_version: bool = False


@dataclass(frozen=True)
class ModuleProgress:
    module_id: int
    module_name: str
    order: int
    teacher_id: int | None
    teacher_name: str | None
    teacher_active: bool
    total_minutes: int
    executed_minutes: int
    remaining_minutes: int
    scheduled_minutes: int
    missing_minutes: int | None
    unplaced_minutes: int


@dataclass(frozen=True)
class SubjectProgress:
    subject_id: int
    subject_name: str
    total_minutes: int
    executed_minutes: int
    remaining_minutes: int
    scheduled_minutes: int
    missing_minutes: int | None
    unplaced_minutes: int
    modules: tuple[ModuleProgress, ...]


@dataclass(frozen=True)
class ClassProgress:
    class_id: int
    class_name: str
    course_id: int
    risk_status: str
    risk_causes: tuple[str, ...]
    deadline_authorized: bool
    no_school_days: bool
    above_35_hours: bool
    total_minutes: int
    executed_minutes: int
    remaining_minutes: int
    scheduled_minutes: int
    missing_minutes: int | None
    unplaced_minutes: int
    school_days_left: int
    weeks_left: float
    required_weekly_hours: float | None
    subjects: tuple[SubjectProgress, ...]


@dataclass(frozen=True)
class TeacherProgress:
    teacher_id: int
    teacher_name: str
    total_minutes: int
    executed_minutes: int
    remaining_minutes: int
    required_weekly_hours: float | None
    above_35_hours: bool
    class_ids: tuple[int, ...]


@dataclass(frozen=True)
class ProgressionResult:
    classes: tuple[ClassProgress, ...]
    teachers: tuple[TeacherProgress, ...]


@dataclass
class _TeacherUnit:
    teacher_id: int
    total_minutes: int
    executed_minutes: int
    school_days: int
    class_ids: set[int]

    @property
    def remaining_minutes(self) -> int:
        return max(0, self.total_minutes - self.executed_minutes)


@dataclass(frozen=True)
class _ClassEvaluation:
    class_input: ClassInput
    subjects: tuple[SubjectProgress, ...]
    total_minutes: int
    executed_minutes: int
    remaining_minutes: int
    scheduled_minutes: int
    unplaced_minutes: int
    missing_minutes: int | None
    effective_days: tuple[date, ...]
    preferred_days: tuple[date, ...]
    hard_days: tuple[date, ...]
    missing_teacher: bool
    unplaced_authorized: bool


@dataclass(frozen=True)
class _TeacherCapacity:
    hard_short: frozenset[int]
    preferred_short: frozenset[int]


def compute_progression(data: ProgressionInput) -> ProgressionResult:
    """Compute the progression report for every class and active teacher."""
    calendar = data.calendar
    slots_by_weekday = _slots_by_weekday(calendar)
    classes_by_id = {item.class_id: item for item in data.classes}
    days_cache: _DaysCache = {}
    units: dict[tuple[object, ...], _TeacherUnit] = {}

    evaluations = [
        _evaluate_class(data, item, slots_by_weekday, classes_by_id, days_cache, units)
        for item in sorted(data.classes, key=lambda row: row.class_id)
    ]
    teacher_capacity = _teacher_capacity_status(
        data, units, calendar, classes_by_id, slots_by_weekday, days_cache
    )
    class_progresses = [
        _class_progress(calendar, evaluation, teacher_capacity, slots_by_weekday)
        for evaluation in evaluations
    ]
    teachers = _teacher_progress(data.teachers, units)
    ordered_classes = tuple(
        sorted(
            class_progresses,
            key=lambda item: (_RISK_ORDER[item.risk_status], item.class_name, item.class_id),
        )
    )
    return ProgressionResult(classes=ordered_classes, teachers=teachers)


def _evaluate_class(
    data: ProgressionInput,
    class_input: ClassInput,
    slots_by_weekday: Mapping[int, tuple[Slot, ...]],
    classes_by_id: Mapping[int, ClassInput],
    days_cache: _DaysCache,
    units: dict[tuple[object, ...], _TeacherUnit],
) -> _ClassEvaluation:
    calendar = data.calendar
    class_id = class_input.class_id
    effective_end = _end_date(calendar, class_input.deadline_authorized)
    effective_days = _days(calendar, (class_id,), effective_end, slots_by_weekday, days_cache)
    preferred_days = _days(
        calendar, (class_id,), calendar.preferred_end_date, slots_by_weekday, days_cache
    )
    hard_days = _days(calendar, (class_id,), calendar.hard_end_date, slots_by_weekday, days_cache)

    subject_progresses: list[SubjectProgress] = []
    for subject in sorted(class_input.subjects, key=lambda item: (item.name, item.subject_id)):
        module_progresses: list[ModuleProgress] = []
        for module in sorted(subject.modules, key=lambda item: (item.order, item.module_id)):
            teacher = (
                data.teachers.get(module.teacher_id) if module.teacher_id is not None else None
            )
            teacher_active = bool(teacher is not None and teacher.active)
            module_progress = _module_progress(
                module, teacher, teacher_active, data.has_published_version
            )
            module_progresses.append(module_progress)
            if teacher_active and teacher is not None:
                _record_teacher_unit(
                    calendar,
                    class_input,
                    subject,
                    module,
                    teacher,
                    slots_by_weekday,
                    classes_by_id,
                    days_cache,
                    effective_days,
                    units,
                )
        subject_progresses.append(
            _subject_progress(subject, tuple(module_progresses), data.has_published_version)
        )

    subjects = tuple(subject_progresses)
    remaining_minutes = sum(item.remaining_minutes for item in subjects)
    unplaced_minutes = sum(item.unplaced_minutes for item in subjects)
    missing_teacher = any(
        module.remaining_minutes > 0 and not module.teacher_active
        for subject in subjects
        for module in subject.modules
    )
    unplaced_authorized = (
        data.has_published_version
        and class_input.deadline_authorized
        and unplaced_minutes > 0
        and remaining_minutes > 0
    )
    return _ClassEvaluation(
        class_input=class_input,
        subjects=subjects,
        total_minutes=sum(item.total_minutes for item in subjects),
        executed_minutes=sum(item.executed_minutes for item in subjects),
        remaining_minutes=remaining_minutes,
        scheduled_minutes=sum(item.scheduled_minutes for item in subjects),
        unplaced_minutes=unplaced_minutes,
        missing_minutes=(
            None
            if not data.has_published_version
            else sum(item.missing_minutes or 0 for item in subjects)
        ),
        effective_days=effective_days,
        preferred_days=preferred_days,
        hard_days=hard_days,
        missing_teacher=missing_teacher,
        unplaced_authorized=unplaced_authorized,
    )


def _class_progress(
    calendar: ProgressionCalendar,
    evaluation: _ClassEvaluation,
    teacher_capacity: _TeacherCapacity,
    slots_by_weekday: Mapping[int, tuple[Slot, ...]],
) -> ClassProgress:
    class_input = evaluation.class_input
    class_id = class_input.class_id
    subjects = evaluation.subjects
    remaining_minutes = evaluation.remaining_minutes
    preferred_days = evaluation.preferred_days
    hard_days = evaluation.hard_days
    school_days_left = len(evaluation.effective_days)
    weeks_left = school_days_left / 5.0
    required_weekly_hours = _weekly_pace(remaining_minutes, school_days_left)
    no_school_days = remaining_minutes > 0 and not hard_days
    week_limit = calendar.class_max_week_minutes
    weekly_threshold = ABOVE_35_HOURS if week_limit is None else week_limit / 60
    above_35_hours = required_weekly_hours is not None and required_weekly_hours > weekly_threshold

    risk_causes: list[str] = []
    if evaluation.missing_teacher:
        risk_causes.append(CAUSE_MODULE_WITHOUT_TEACHER)
    if no_school_days:
        risk_causes.append(CAUSE_NO_SCHOOL_DAYS)

    remaining_teacher_ids = {
        module.teacher_id
        for subject in subjects
        for module in subject.modules
        if module.remaining_minutes > 0 and module.teacher_id is not None and module.teacher_active
    }
    class_capacity_short = False
    teacher_hard_short = False
    if remaining_minutes > 0 and hard_days:
        class_capacity_short = (
            _class_capacity(calendar, hard_days, class_id, slots_by_weekday) < remaining_minutes
        )
        teacher_hard_short = bool(remaining_teacher_ids & teacher_capacity.hard_short)
        if class_capacity_short:
            risk_causes.append(CAUSE_CLASS_WITHOUT_FREE_HOURS)
        if teacher_hard_short:
            risk_causes.append(CAUSE_TEACHER_WITHOUT_FREE_HOURS)

    if (
        evaluation.missing_teacher
        or no_school_days
        or evaluation.unplaced_authorized
        or class_capacity_short
        or teacher_hard_short
    ):
        risk_status = RISK_DOES_NOT_FIT
    elif remaining_minutes == 0:
        risk_status = RISK_ON_TRACK
    else:
        class_fits_preferred = (
            bool(preferred_days)
            and _class_capacity(calendar, preferred_days, class_id, slots_by_weekday)
            >= remaining_minutes
        )
        teacher_fits_preferred = not (remaining_teacher_ids & teacher_capacity.preferred_short)
        risk_status = (
            RISK_ON_TRACK
            if class_fits_preferred and teacher_fits_preferred
            else RISK_NEEDS_EXTENSION
        )

    return ClassProgress(
        class_id=class_id,
        class_name=class_input.name,
        course_id=class_input.course_id,
        risk_status=risk_status,
        risk_causes=tuple(risk_causes),
        deadline_authorized=class_input.deadline_authorized,
        no_school_days=no_school_days,
        above_35_hours=above_35_hours,
        total_minutes=evaluation.total_minutes,
        executed_minutes=evaluation.executed_minutes,
        remaining_minutes=remaining_minutes,
        scheduled_minutes=evaluation.scheduled_minutes,
        missing_minutes=evaluation.missing_minutes,
        unplaced_minutes=evaluation.unplaced_minutes,
        school_days_left=school_days_left,
        weeks_left=weeks_left,
        required_weekly_hours=required_weekly_hours,
        subjects=subjects,
    )


def _module_progress(
    module: ModuleInput,
    teacher: TeacherRef | None,
    teacher_active: bool,
    has_published_version: bool,
) -> ModuleProgress:
    remaining = max(0, module.required_minutes - module.executed_minutes)
    scheduled = module.scheduled_minutes if has_published_version else 0
    unplaced = module.unplaced_minutes if has_published_version else 0
    missing = max(0, remaining - scheduled) if has_published_version else None
    return ModuleProgress(
        module_id=module.module_id,
        module_name=module.name,
        order=module.order,
        teacher_id=module.teacher_id,
        teacher_name=teacher.name if teacher is not None else None,
        teacher_active=teacher_active,
        total_minutes=module.required_minutes,
        executed_minutes=module.executed_minutes,
        remaining_minutes=remaining,
        scheduled_minutes=scheduled,
        missing_minutes=missing,
        unplaced_minutes=unplaced,
    )


def _subject_progress(
    subject: SubjectInput,
    modules: tuple[ModuleProgress, ...],
    has_published_version: bool,
) -> SubjectProgress:
    missing = (
        None if not has_published_version else sum(item.missing_minutes or 0 for item in modules)
    )
    return SubjectProgress(
        subject_id=subject.subject_id,
        subject_name=subject.name,
        total_minutes=sum(item.total_minutes for item in modules),
        executed_minutes=sum(item.executed_minutes for item in modules),
        remaining_minutes=sum(item.remaining_minutes for item in modules),
        scheduled_minutes=sum(item.scheduled_minutes for item in modules),
        missing_minutes=missing,
        unplaced_minutes=sum(item.unplaced_minutes for item in modules),
        modules=modules,
    )


def _record_teacher_unit(
    calendar: ProgressionCalendar,
    class_input: ClassInput,
    subject: SubjectInput,
    module: ModuleInput,
    teacher: TeacherRef,
    slots_by_weekday: Mapping[int, tuple[Slot, ...]],
    classes_by_id: Mapping[int, ClassInput],
    days_cache: _DaysCache,
    effective_days: tuple[date, ...],
    units: dict[tuple[object, ...], _TeacherUnit],
) -> None:
    if module.joint_unit_key is not None:
        key: tuple[object, ...] = (
            "joint",
            module.joint_unit_key,
            module.module_id,
            module.teacher_id,
        )
        member_ids = tuple(sorted({*module.joint_class_ids, class_input.class_id}))
        authorized = all(
            class_id in classes_by_id and classes_by_id[class_id].deadline_authorized
            for class_id in member_ids
        )
        end = _end_date(calendar, authorized)
        school_days = len(_days(calendar, member_ids, end, slots_by_weekday, days_cache))
        class_ids = {class_input.class_id, *member_ids}
    else:
        key = ("class", class_input.class_id, subject.subject_id, module.module_id)
        school_days = len(effective_days)
        class_ids = {class_input.class_id}

    existing = units.get(key)
    if existing is None:
        units[key] = _TeacherUnit(
            teacher_id=teacher.teacher_id,
            total_minutes=module.required_minutes,
            executed_minutes=module.executed_minutes,
            school_days=school_days,
            class_ids=class_ids,
        )
        return
    existing.total_minutes = max(existing.total_minutes, module.required_minutes)
    existing.executed_minutes = max(existing.executed_minutes, module.executed_minutes)
    existing.school_days = min(existing.school_days, school_days)
    existing.class_ids |= class_ids


def _teacher_capacity_status(
    data: ProgressionInput,
    units: Mapping[tuple[object, ...], _TeacherUnit],
    calendar: ProgressionCalendar,
    classes_by_id: Mapping[int, ClassInput],
    slots_by_weekday: Mapping[int, tuple[Slot, ...]],
    days_cache: _DaysCache,
) -> _TeacherCapacity:
    """Compare each teacher's total demand with their capacity over all their classes."""
    by_teacher: dict[int, list[_TeacherUnit]] = defaultdict(list)
    for unit in units.values():
        teacher = data.teachers.get(unit.teacher_id)
        if teacher is None or not teacher.active:
            continue
        by_teacher[unit.teacher_id].append(unit)
    hard_short: set[int] = set()
    preferred_short: set[int] = set()
    for teacher_id, teacher_units in by_teacher.items():
        demand = sum(unit.remaining_minutes for unit in teacher_units)
        if demand <= 0:
            continue
        class_ids = tuple(
            sorted(
                {
                    class_id
                    for unit in teacher_units
                    for class_id in unit.class_ids
                    if class_id in classes_by_id
                }
            )
        )
        if not class_ids:
            continue
        hard_capacity = _teacher_window_capacity(
            calendar,
            class_ids,
            calendar.hard_end_date,
            slots_by_weekday,
            days_cache,
            teacher_id,
        )
        if hard_capacity < demand:
            hard_short.add(teacher_id)
            continue
        preferred_capacity = _teacher_window_capacity(
            calendar,
            class_ids,
            calendar.preferred_end_date,
            slots_by_weekday,
            days_cache,
            teacher_id,
        )
        if preferred_capacity < demand:
            preferred_short.add(teacher_id)
    return _TeacherCapacity(frozenset(hard_short), frozenset(preferred_short))


def _teacher_window_capacity(
    calendar: ProgressionCalendar,
    class_ids: tuple[int, ...],
    end: date,
    slots_by_weekday: Mapping[int, tuple[Slot, ...]],
    days_cache: _DaysCache,
    teacher_id: int,
) -> int:
    """Teacher slots on the union of their classes' school days, minus impossibilities."""
    class_day_sets: dict[int, set[date]] = {}
    union_days: set[date] = set()
    for class_id in class_ids:
        class_days = set(_days(calendar, (class_id,), end, slots_by_weekday, days_cache))
        class_day_sets[class_id] = class_days
        union_days.update(class_days)
    total = 0
    minutes_by_key: dict[tuple[int, frozenset[int], frozenset[frozenset[int]]], int] = {}
    for day in sorted(union_days):
        present_classes = [class_id for class_id in class_ids if day in class_day_sets[class_id]]
        teacher_impossible = calendar.teacher_impossible_on(teacher_id, day)
        class_impossible = frozenset(
            calendar.class_impossible_on(class_id, day) for class_id in present_classes
        )
        key = (day.weekday(), teacher_impossible, class_impossible)
        if key not in minutes_by_key:
            minutes_by_key[key] = sum(
                slot.minutes
                for slot in slots_by_weekday.get(day.weekday(), ())
                if slot.slot_id not in teacher_impossible
                and any(slot.slot_id not in impossible for impossible in class_impossible)
            )
        total += minutes_by_key[key]
    return total


def _teacher_progress(
    teachers: Mapping[int, TeacherRef],
    units: Mapping[tuple[object, ...], _TeacherUnit],
) -> tuple[TeacherProgress, ...]:
    by_teacher: dict[int, list[_TeacherUnit]] = defaultdict(list)
    for unit in units.values():
        by_teacher[unit.teacher_id].append(unit)
    progresses: list[TeacherProgress] = []
    for teacher_id in sorted(by_teacher):
        teacher = teachers.get(teacher_id)
        if teacher is None or not teacher.active:
            continue
        teacher_units = by_teacher[teacher_id]
        total = sum(unit.total_minutes for unit in teacher_units)
        executed = sum(unit.executed_minutes for unit in teacher_units)
        remaining = sum(unit.remaining_minutes for unit in teacher_units)
        pace: float | None
        if remaining == 0:
            pace = 0.0
        elif any(unit.remaining_minutes > 0 and unit.school_days == 0 for unit in teacher_units):
            pace = None
        else:
            pace = sum(
                _weekly_pace(unit.remaining_minutes, unit.school_days) or 0.0
                for unit in teacher_units
            )
        class_ids = tuple(sorted({cid for unit in teacher_units for cid in unit.class_ids}))
        progresses.append(
            TeacherProgress(
                teacher_id=teacher_id,
                teacher_name=teacher.name,
                total_minutes=total,
                executed_minutes=executed,
                remaining_minutes=remaining,
                required_weekly_hours=pace,
                above_35_hours=pace is not None and pace > ABOVE_35_HOURS,
                class_ids=class_ids,
            )
        )
    return tuple(sorted(progresses, key=lambda item: (item.teacher_name, item.teacher_id)))


def _end_date(calendar: ProgressionCalendar, authorized: bool) -> date:
    return calendar.hard_end_date if authorized else calendar.preferred_end_date


def _weekly_pace(remaining_minutes: int, school_days: int) -> float | None:
    if remaining_minutes == 0:
        return 0.0
    if school_days <= 0:
        return None
    return (remaining_minutes / 60.0) / (school_days / 5.0)


def _slots_by_weekday(calendar: ProgressionCalendar) -> dict[int, tuple[Slot, ...]]:
    grouped: dict[int, list[Slot]] = defaultdict(list)
    for slot in calendar.slots:
        grouped[slot.weekday].append(slot)
    return {weekday: tuple(rows) for weekday, rows in grouped.items()}


def _days(
    calendar: ProgressionCalendar,
    class_ids: tuple[int, ...],
    end: date,
    slots_by_weekday: Mapping[int, tuple[Slot, ...]],
    days_cache: _DaysCache,
) -> tuple[date, ...]:
    key = (class_ids, end)
    if key not in days_cache:
        days_cache[key] = _eligible_days(calendar, class_ids, end, slots_by_weekday)
    return days_cache[key]


def _eligible_days(
    calendar: ProgressionCalendar,
    class_ids: tuple[int, ...],
    end: date,
    slots_by_weekday: Mapping[int, tuple[Slot, ...]],
) -> tuple[date, ...]:
    first = max(calendar.today, calendar.start_date)
    if end < first or not slots_by_weekday:
        return ()
    weekdays = set(slots_by_weekday)
    days = grid_dates(first, end, weekdays)
    eligible: list[date] = []
    for day in days:
        if day in calendar.blocked_dates:
            continue
        slots_today = slots_by_weekday.get(day.weekday(), ())
        allowed = False
        for class_id in class_ids:
            if day in calendar.class_blocked_dates.get(class_id, frozenset()):
                allowed = False
                break
            impossible = calendar.class_impossible_on(class_id, day)
            if not any(slot.slot_id not in impossible for slot in slots_today):
                allowed = False
                break
            allowed = True
        if allowed:
            eligible.append(day)
    return tuple(eligible)


def _class_capacity(
    calendar: ProgressionCalendar,
    days: tuple[date, ...],
    class_id: int,
    slots_by_weekday: Mapping[int, tuple[Slot, ...]],
) -> int:
    """Free grid minutes of a class, never above its day and week limits."""
    by_week: dict[tuple[int, int], int] = defaultdict(int)
    for day in days:
        impossible = calendar.class_impossible_on(class_id, day)
        free = sum(
            slot.minutes
            for slot in slots_by_weekday.get(day.weekday(), ())
            if slot.slot_id not in impossible
        )
        by_week[day.isocalendar()[:2]] += _capped(free, calendar.class_max_day_minutes)
    week_limit = calendar.class_max_week_minutes
    this_week = calendar.today.isocalendar()[:2]
    given = calendar.class_week_given_minutes.get(class_id, 0)
    left_this_week = None if week_limit is None else max(week_limit - given, 0)
    return sum(
        _capped(minutes, left_this_week if week == this_week else week_limit)
        for week, minutes in by_week.items()
    )


def _capped(minutes: int, limit: int | None) -> int:
    return minutes if limit is None else min(minutes, limit)
