"""The hours of student groups, chosen before the timetable search (S21).

``plan_groups`` picks the group lessons and returns the snapshot with facts that every
pass already knows: the lessons themselves, a pin for the linked subject, blocks for the
other lessons of the classes, a meeting of the group teacher, the busy room, the count in
the simultaneous limits and what is left of the teacher limits. A group is a request: a
prohibition wins over it, and what does not fit goes to ``group_missing``.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, time, timedelta
from itertools import combinations, pairwise
from typing import NamedTuple

from app.scheduler.domain.calendar import Period, normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    PlanningSnapshot,
    Unavailability,
    UnavailableResource,
    is_physically_protected,
)
from app.scheduler.domain.candidate_validation import (
    class_day_shape,
    local_interval,
    usable_class_hours,
)
from app.scheduler.domain.capacity import (
    eligible_periods,
    residual_minutes,
    room_free,
    rooms_for,
)
from app.scheduler.domain.class_day_shape import compliant_day_possible
from app.scheduler.domain.pins import open_pins
from app.scheduler.domain.role_capacity import TeacherMeeting, iso_week_of
from app.scheduler.domain.rule_primitives import (
    AssignmentBlock,
    GroupLesson,
    Pin,
    SchoolRuleSet,
)
from app.scheduler.domain.teacher_limits import TeacherWeeks, remaining_limits
from app.scheduler.domain.travel import lesson_building

_Key = tuple[time, time]
_Week = tuple[int, int]


class GroupClass(NamedTuple):
    class_id: int
    # The units of the linked subject in the class, a predecessor first; empty: unlinked.
    unit_ids: tuple[int, ...] = ()
    pin_sentence: str = ""


@dataclass(frozen=True)
class StudentGroupNeed:
    group_id: int
    teacher_id: int
    room_id: int
    sentence: str
    weekly_minutes: int
    lessons_per_day: int
    starts_on: date | None
    ends_on: date | None
    subject_id: int | None
    classes: tuple[GroupClass, ...]
    # The hours that the subject windows close to the group's lessons.
    closed: tuple[Period, ...] = ()

    @property
    def class_ids(self) -> tuple[int, ...]:
        return tuple(row.class_id for row in self.classes)


def linked_units(
    assignments: Iterable[Assignment],
    precedences: Iterable[tuple[int, int]],
    class_id: int,
    subject_id: int,
) -> tuple[int, ...]:
    """The units of the subject that the class attends, each after its predecessors."""
    before: dict[int, list[int]] = defaultdict(list)
    for source, target in precedences:
        before[target].append(source)

    def depth(unit_id: int) -> int:
        return max((depth(row) + 1 for row in before.get(unit_id, ())), default=0)

    units = [
        row.assignment_id
        for row in assignments
        if row.subject_id == subject_id and class_id in row.class_ids
    ]
    return tuple(sorted(units, key=lambda row: (depth(row), row)))


@dataclass(frozen=True)
class _Slot:
    """One time on one date where the group could have a lesson."""

    period: Period  # in the building of the group room
    class_ids: tuple[int, ...]
    # One entry per distinct linked unit list: the units, the class period and the sentence.
    linked: tuple[tuple[tuple[int, ...], Period, str], ...]
    marks: int = 0
    position: int = 2  # 0 first hour of the day, 1 last, 2 any other
    at_lunch: bool = False  # one of the two reasons for a last resort

    @property
    def key(self) -> _Key:
        return self.period.start_local, self.period.end_local

    @property
    def week(self) -> _Week:
        return iso_week_of(self.period.school_date)

    @property
    def weekday(self) -> int:
        return self.period.school_date.weekday()

    @property
    def linked_ids(self) -> frozenset[int]:
        return frozenset(unit for units, _, _ in self.linked for unit in units)


@dataclass
class _Days:
    """What one group can do on each date, before any other group is chosen."""

    slots: dict[date, dict[_Key, _Slot]]
    grid: dict[int, list[_Key]]  # the times of each weekday, free or not
    open_dates: set[date]
    lesson_minutes: int


@dataclass(frozen=True)
class _Block:
    """One or two consecutive times of one weekday."""

    weekday: int
    keys: tuple[_Key, ...]


def _minutes_of(value: time) -> int:
    return value.hour * 60 + value.minute


def _same_time(first: Period, second: Period) -> bool:
    return (first.start_utc, first.end_utc) == (second.start_utc, second.end_utc)


def _widened(period: Period, minutes: int) -> Period:
    """The period plus ``minutes`` on each side, inside its day."""
    if not minutes:
        return period
    start = max(0, _minutes_of(period.start_local) - minutes)
    end = min(24 * 60 - 1, _minutes_of(period.end_local) + minutes)
    return normalize_period(
        period.school_date,
        time(*divmod(start, 60)),
        time(*divmod(end, 60)),
        period.timezone_name,
    )


def _margins(period: Period, minutes: int) -> tuple[Period, ...]:
    """The travel time before and after the period."""
    wide = _widened(period, minutes)
    sides = ((wide.start_local, period.start_local), (period.end_local, wide.end_local))
    return tuple(
        normalize_period(period.school_date, start, end, period.timezone_name)
        for start, end in sides
        if start < end
    )


class _Planner:
    def __init__(self, snapshot: PlanningSnapshot, periods: tuple[Period, ...]) -> None:
        self.snapshot = snapshot
        self.periods = periods
        self.rules = snapshot.school_rules or SchoolRuleSet()
        self.by_date: dict[date, list[Period]] = defaultdict(list)
        for period in periods:
            self.by_date[period.school_date].append(period)
        self.common_minutes = Counter(row.duration_minutes for row in periods).most_common(1)
        self.pins: dict[date, list[Pin]] = defaultdict(list)
        for pin in open_pins(snapshot):
            self.pins[pin.periods[0].school_date].append(pin)
        self.eligible: dict[int, frozenset[tuple[date, _Key]]] = {}
        self.weeks = TeacherWeeks(self.rules.teacher_limits)
        self.weeks.add_lessons(
            snapshot.protected_lessons, {row.assignment_id: row for row in snapshot.assignments}
        )
        self.class_units: dict[int, list[Assignment]] = defaultdict(list)
        for unit in snapshot.assignments:
            for class_id in unit.class_ids:
                self.class_units[class_id].append(unit)
        # ``(teacher, week) -> minutes`` of the lessons that stay and of the groups chosen.
        self.role_minutes: Counter[tuple[int, _Week]] = Counter()
        for lesson in snapshot.protected_lessons:
            owner = snapshot.assignment_for(lesson.assignment_id)
            teacher = lesson.teacher_id or owner.teacher_id
            week = iso_week_of(lesson.period.school_date)
            self.role_minutes[teacher, week] += lesson.period.duration_minutes
        self.possible: dict[tuple[int, date, frozenset], bool] = {}
        # ``(class, day) -> (shape, grid hours, hours still usable)``: the group changes none.
        self.class_days: dict[tuple[int, date], tuple] = {}
        # Most classes share their hours: ``(free, grid, shape) -> a day can comply``.
        self.compliant: dict[tuple, bool] = {}
        # The chosen lessons, by date.
        self.taken: dict[date, list[tuple[StudentGroupNeed, _Slot]]] = defaultdict(list)
        self.missing: Counter[str] = Counter()

    # ------------------------------------------------------------------ one group, alone

    def travel_between(self, first: int | None, second: int | None) -> int:
        differ = first is not None and second is not None and first != second
        return self.snapshot.travel_minutes if differ else 0

    def room_building(self, need: StudentGroupNeed) -> int | None:
        return self.snapshot.room_building.get(need.room_id)

    def grid_on(self, building_id: int | None, day: date) -> dict[_Key, Period]:
        return {
            (row.start_local, row.end_local): row
            for row in self.by_date.get(day, ())
            if building_id is None or row.building_id in (None, building_id)
        }

    def usable_units(self, need: StudentGroupNeed) -> dict[int, tuple[int, ...]]:
        """The linked units of each class that still have hours and a teacher to give them."""
        linked = {row.class_id: row.unit_ids for row in need.classes}

        def usable(unit_id: int) -> bool:
            unit = self.snapshot.assignment_for(unit_id)
            return (
                unit is not None
                and unit.teacher_id != need.teacher_id
                and not self.snapshot.teacher_is_inactive(unit.teacher_id)
                and residual_minutes(self.snapshot, unit_id) > 0
                # A joint lesson with an unlinked class of the group cannot serve.
                and all(unit_id in linked[row] for row in unit.class_ids if row in linked)
            )

        return {key: tuple(filter(usable, units)) for key, units in linked.items()}

    def report_split_lessons(self, need: StudentGroupNeed) -> None:
        """A linked class cannot be met when its lesson is joint with an unlinked one."""
        linked = {row.class_id: row.unit_ids for row in need.classes}
        usable = self.usable_units(need)
        minutes = sum(
            slot.period.duration_minutes
            for rows in self.taken.values()
            for other, slot in rows
            if other is need
        )
        for row in need.classes:
            split = any(
                unit_id not in linked.get(class_id, (unit_id,))
                for unit_id in row.unit_ids
                if (unit := self.snapshot.assignment_for(unit_id)) is not None
                for class_id in unit.class_ids
            )
            if minutes and split and not usable[row.class_id]:
                self.missing[row.pin_sentence or need.sentence] += minutes

    def unit_can(self, need: StudentGroupNeed, unit_id: int, period: Period) -> bool:
        if unit_id not in self.eligible:
            self.eligible[unit_id] = frozenset(
                (row.school_date, (row.start_local, row.end_local))
                for row in eligible_periods(
                    self.snapshot, self.snapshot.assignment_for(unit_id), self.periods
                )
            )
        if (period.school_date, (period.start_local, period.end_local)) not in self.eligible[
            unit_id
        ]:
            return False
        unit = self.snapshot.assignment_for(unit_id)
        return any(
            room != need.room_id and room_free(self.snapshot, room, period)
            for room in rooms_for(self.snapshot, unit, period)
        )

    def teacher_of(self, unit_id: int) -> int:
        return self.snapshot.assignment_for(unit_id).teacher_id

    def unit_teachers(self, unit_ids: Iterable[int]) -> set[int]:
        return {self.teacher_of(row) for row in unit_ids}

    def days_of(self, need: StudentGroupNeed) -> _Days:
        snapshot = self.snapshot
        units = self.usable_units(need)
        first = max(snapshot.origin, need.starts_on or snapshot.origin)
        end = snapshot.assignment_end_date(need)
        last = min(end, need.ends_on or end)
        room_grid = self.room_building(need)
        room_grid = snapshot.building_grid.get(room_grid, room_grid)
        days = _Days({}, {}, set(), 0)
        lengths: Counter[int] = Counter()
        day = first
        while day <= last:
            present = tuple(row for row in need.class_ids if not snapshot.blocked_on(row, day))
            if present and day not in snapshot.blocked_dates:
                self.add_day(need, days, lengths, day, present, units, room_grid)
            day += timedelta(days=1)
        common = lengths.most_common(1) or self.common_minutes
        days.lesson_minutes = common[0][0] if common else 0
        return days

    def add_day(self, need, days, lengths, day, present, units, room_grid) -> None:
        snapshot = self.snapshot
        grid_of = {row: snapshot.grid_building_for_class_on(row, day) for row in present}
        linked = [row for row in present if units[row]]
        grids = [self.grid_on(grid_of[row], day) for row in linked]
        if not grids:
            grids = [self.grid_on(room_grid, day) or self.grid_on(grid_of[present[0]], day)]
        keys = sorted(set.intersection(*(set(grid) for grid in grids)))
        if any(
            not is_physically_protected(snapshot, period)
            for grid in grids
            for period in grid.values()
        ):
            days.open_dates.add(day)
        days.grid[day.weekday()] = sorted({*days.grid.get(day.weekday(), ()), *keys})
        closed = [row for row in need.closed if row.school_date == day]
        for index, key in enumerate(keys):
            views = [grid[key] for grid in grids]
            views.append(replace(views[0], building_id=room_grid if views[0].building_id else None))
            period = replace(views[0], building_id=self.room_building(need))
            if is_physically_protected(snapshot, period):
                continue
            lengths[period.duration_minutes] += 1
            if any(row.overlaps(view) for row in closed for view in views):
                continue
            slot = self.slot_at(need, period, views, present, units, grid_of)
            if slot is None:
                continue
            position = 0 if index == 0 else 1 if index == len(keys) - 1 else 2
            days.slots.setdefault(day, {})[key] = replace(
                slot, position=position, at_lunch=self.at_lunch(period, present)
            )

    def at_lunch(self, period: Period, class_ids: Sequence[int]) -> bool:
        """The lesson takes time of the lunch of its classes: only when nothing else is free."""
        hours, lunch = self.rules.class_hours, self.snapshot.lunch_rule
        start, end = _minutes_of(period.start_local), _minutes_of(period.end_local)
        for class_id in class_ids:
            building = self.snapshot.class_building_on(class_id, period.school_date)
            turns = hours.turns_for(building) if hours else ()
            if not turns and lunch:
                turns = ((lunch.window_start_minutes, lunch.window_end_minutes),)
            if any(start < right and left < end for left, right in turns):
                return True
        return False

    def slot_at(self, need, period, views, present, units, grid_of) -> _Slot | None:
        """The lesson at this time, or None when something forbids it."""
        snapshot = self.snapshot
        day = period.school_date
        teacher = need.teacher_id
        if snapshot.teacher_is_inactive(teacher):
            return None
        for view in views:
            if (
                snapshot.teacher_forbidden(teacher, view)
                or any(
                    row.overlaps(view)
                    for row in snapshot.hard_unavailable_on(
                        UnavailableResource.TEACHER, teacher, day
                    )
                )
                or not room_free(snapshot, need.room_id, view)
            ):
                return None
        if self.meets_protected(need, period, present):
            return None
        linked: dict[tuple[int, ...], tuple[Period, str]] = {}
        sentences = {row.class_id: row.pin_sentence for row in need.classes}
        for class_id in present:
            own = self.grid_on(grid_of[class_id], day).get((period.start_local, period.end_local))
            if units[class_id]:
                if not any(self.unit_can(need, row, own) for row in units[class_id]):
                    return None
                linked.setdefault(units[class_id], (own, sentences[class_id] or need.sentence))
            elif own is not None and self.class_closed(class_id, own):
                return None
            elif any(
                row.overlaps(view)
                for view in views
                for row in snapshot.hard_unavailable_on(UnavailableResource.CLASS, class_id, day)
            ):
                return None
        if self.meets_pin(need, period, present):
            return None
        teachers = {teacher}.union(*(self.unit_teachers(row) for row in linked))
        marks = sum(
            any(
                row.overlaps(view)
                for view in views
                for row in snapshot.soft_unavailable_on(UnavailableResource.TEACHER, one, day)
            )
            for one in teachers
        )
        # One teacher cannot give two different linked lessons at one time.
        entries = [{(self.teacher_of(unit), unit) for unit in units} for units in linked]
        if any(
            one == other and first_unit != second_unit
            for first, second in combinations(entries, 2)
            for one, first_unit in first
            for other, second_unit in second
        ):
            return None
        rows = tuple((key, own, sentence) for key, (own, sentence) in linked.items())
        return _Slot(period, present, rows, marks)

    def class_closed(self, class_id: int, period: Period) -> bool:
        """School rules forbid every lesson of the class at this time."""
        rules = self.snapshot.school_rules
        own = self.class_units.get(class_id, ())
        return bool(rules and own) and all(rules.blocks(row.assignment_id, period) for row in own)

    def meets_protected(self, need, period, present) -> bool:
        room_building = self.room_building(need)
        for lesson in self.snapshot.protected_on(period.school_date):
            owner = self.snapshot.assignment_for(lesson.assignment_id)
            if (lesson.teacher_id or owner.teacher_id) != need.teacher_id and set(
                owner.class_ids
            ).isdisjoint(present):
                continue
            travel = self.travel_between(room_building, lesson_building(self.snapshot, lesson))
            if _widened(period, travel).overlaps(lesson.period):
                return True
        return False

    def meets_pin(self, need, period, present) -> bool:
        """A lesson that a school rule asks at this time wins over the group."""
        for pin in self.pins.get(period.school_date, ()):
            if not any(row.overlaps(period) for row in pin.periods):
                continue
            owners = [self.snapshot.assignment_for(row) for row in pin.assignment_ids]
            if need.room_id in pin.room_ids or any(
                row.teacher_id == need.teacher_id or not set(row.class_ids).isdisjoint(present)
                for row in owners
            ):
                return True
        return False

    # ------------------------------------------------------------------ against the others

    def busy_people(self, need: StudentGroupNeed, slot: _Slot):
        """``(teacher, linked unit or None, building)`` of everybody who teaches then."""
        yield need.teacher_id, None, slot.period.building_id
        for units, own, _ in slot.linked:
            for unit in units:
                yield self.teacher_of(unit), unit, own.building_id

    def clash_travel(self, need, slot: _Slot, other, chosen: _Slot) -> int | None:
        """The travel needed between the two lessons; None when they share nobody."""
        together = _same_time(slot.period, chosen.period)
        trips = [
            self.travel_between(here, there)
            for teacher, unit, here in self.busy_people(need, slot)
            for someone, same, there in self.busy_people(other, chosen)
            # One joint lesson can serve both groups, at one time.
            if teacher == someone and (unit is None or unit != same or not together)
        ]
        trips += self.split_trips(slot, chosen)
        trips += self.split_trips(chosen, slot)
        if not set(chosen.class_ids).isdisjoint(slot.class_ids):
            trips.append(self.travel_between(slot.period.building_id, chosen.period.building_id))
        return max(trips, default=None)

    def split_trips(self, asking: _Slot, other: _Slot) -> Iterable[int]:
        """The travel of the classes of ``other`` from a linked lesson that ``asking`` needs."""
        day = asking.period.school_date
        together = _same_time(asking.period, other.period)
        for unit_id in asking.linked_ids:
            if together and unit_id in other.linked_ids:
                continue
            for class_id in self.snapshot.assignment_for(unit_id).class_ids:
                if class_id in other.class_ids:
                    building = self.snapshot.class_building_on(class_id, day)
                    yield self.travel_between(building, other.period.building_id)

    def fits(self, need: StudentGroupNeed, slot: _Slot) -> bool:
        period = slot.period
        day = period.school_date
        reach = timedelta(minutes=self.snapshot.travel_minutes)
        for other, chosen in self.taken.get(day, ()):
            # Too far apart to clash, whoever is in them.
            if (
                chosen.period.start_utc >= period.end_utc + reach
                or period.start_utc >= chosen.period.end_utc + reach
            ):
                continue
            travel = self.clash_travel(need, slot, other, chosen)
            # The lessons of one group are all in its room: no trip between them.
            if other.group_id == need.group_id and travel is not None:
                travel = 0
            if (travel is not None or other.room_id == need.room_id) and _widened(
                period, travel or 0
            ).overlaps(chosen.period):
                return False
        if self.weeks.refusing(need.teacher_id, slot.class_ids, day, period.duration_minutes):
            return False
        return self.within_role_cap(need, period) and self.within_simultaneous(need, slot)

    def within_role_cap(self, need: StudentGroupNeed, period: Period) -> bool:
        cap = self.snapshot.teaching_cap_for_period(need.teacher_id, period)
        if cap is None:
            return True
        used = self.role_minutes[need.teacher_id, iso_week_of(period.school_date)]
        return used + period.duration_minutes <= cap

    def within_simultaneous(self, need: StudentGroupNeed, slot: _Slot) -> bool:
        day = slot.period.school_date
        for limit in self.rules.simultaneous_limits:
            if need.subject_id not in limit.subject_ids or day not in limit.days:
                continue
            groups = [
                chosen
                for other, chosen in self.taken.get(day, ())
                if other.subject_id in limit.subject_ids and chosen.period.overlaps(slot.period)
            ]
            linked = {units for row in (slot, *groups) for units, _, _ in row.linked}
            counted = {unit for units in linked for unit in units}
            busy = [*limit.given]
            busy += [
                lesson.period
                for lesson in self.snapshot.protected_on(day)
                if lesson.assignment_id in limit.assignment_ids
                and lesson.assignment_id not in counted
            ]
            others = sum(row.overlaps(slot.period) for row in busy) + len(groups)
            if others + len(linked) + 1 > limit.maximum:
                return False
        return True

    def take(self, need: StudentGroupNeed, slot: _Slot) -> None:
        day = slot.period.school_date
        self.taken[day].append((need, slot))
        self.role_minutes[need.teacher_id, slot.week] += slot.period.duration_minutes
        self.weeks.add(need.teacher_id, slot.class_ids, day, slot.period.duration_minutes)

    def release(self, need: StudentGroupNeed, slot: _Slot) -> None:
        day = slot.period.school_date
        self.taken[day].remove((need, slot))
        self.role_minutes[need.teacher_id, slot.week] -= slot.period.duration_minutes
        self.weeks.add(need.teacher_id, slot.class_ids, day, slot.period.duration_minutes, -1)

    def take_all(self, need: StudentGroupNeed, slots: Sequence[_Slot]) -> bool:
        done = []
        for slot in slots:
            if not self.fits(need, slot):
                for row in done:
                    self.release(need, row)
                return False
            self.take(need, slot)
            done.append(slot)
        return True

    # ------------------------------------------------------------------ the choice

    def last_resort(self, slots: Sequence[_Slot]) -> bool:
        """Lunch hours, or a day on which a class could no longer keep the short day."""
        if any(slot.at_lunch for slot in slots):
            return True
        if not (self.rules.class_hours and self.rules.class_hours.short_day):
            return False
        day = slots[0].period.school_date
        for class_id in slots[0].class_ids:
            chosen = [row for _, row in self.taken.get(day, ()) if class_id in row.class_ids]
            group = frozenset(local_interval(row.period) for row in (*slots, *chosen))
            if not self.day_possible(class_id, day, group):
                return True
        return False

    def day_possible(self, class_id: int, day: date, group: frozenset) -> bool:
        """The hours outside the group times still make a compliant day of the class."""
        key = class_id, day, group
        if key not in self.possible:
            units = self.class_units.get(class_id)
            if (class_id, day) not in self.class_days:
                shape, hours = class_day_shape(self.snapshot, class_id, day)
                usable = usable_class_hours(self.snapshot, class_id, units or (), day, hours)
                self.class_days[class_id, day] = shape, hours, usable
            shape, hours, usable = self.class_days[class_id, day]
            outside = [
                (start, end)
                for start, end in usable
                if all(end <= left or start >= right for left, right in group)
            ]
            shape = replace(shape, group=tuple(sorted(group)))
            same = tuple(outside), hours, shape
            if same not in self.compliant:
                self.compliant[same] = compliant_day_possible(outside, hours, shape)
            # A class without lessons of its own has no day to keep.
            self.possible[key] = not units or self.compliant[same]
        return self.possible[key]

    def free_slots(self, need: StudentGroupNeed, days: _Days) -> int:
        return sum(self.fits(need, slot) for rows in days.slots.values() for slot in rows.values())

    def choose(self, need: StudentGroupNeed, days: _Days, published: Sequence[GroupLesson]) -> None:
        if not days.lesson_minutes:
            return
        per_week = max(
            1, (2 * need.weekly_minutes + days.lesson_minutes) // (2 * days.lesson_minutes)
        )
        by_week: dict[_Week, list[date]] = defaultdict(list)
        for day in sorted(days.open_dates):
            by_week[iso_week_of(day)].append(day)
        pattern, resort = _pattern(self, need, days, by_week, per_week)
        kept: dict[_Week, list[GroupLesson]] = defaultdict(list)
        for lesson in published:
            kept[iso_week_of(lesson.period.school_date)].append(lesson)
        for week, dates in sorted(by_week.items()):
            rows = kept.get(week, ())
            self.plan_week(need, days, week, dates, per_week, pattern, resort, rows)

    def plan_week(self, need, days, week, dates, per_week, pattern, resort, published) -> None:
        used: dict[date, list[_Key]] = defaultdict(list)
        for day, rows in self.taken.items():
            if iso_week_of(day) == week:
                used[day] += [slot.key for other, slot in rows if other.group_id == need.group_id]
        given = sum(len(rows) for rows in used.values())
        room = sum(not used.get(day) for day in dates) * need.lessons_per_day
        left = min(per_week - given, room)

        def place(slots: Sequence[_Slot | None]) -> None:
            nonlocal left
            if len(slots) <= left and all(slots) and self.take_all(need, slots):
                used[slots[0].period.school_date] += [slot.key for slot in slots]
                left -= len(slots)

        for lesson in published:
            day = lesson.period.school_date
            key = lesson.period.start_local, lesson.period.end_local
            if not used.get(day) or self.pairs(need, days, day, used[day], key):
                place([days.slots.get(day, {}).get(key)])
        dates_by_weekday = {day.weekday(): day for day in dates}
        for block in pattern:
            day = dates_by_weekday.get(block.weekday)
            if day is not None and not used.get(day):
                slots = [days.slots.get(day, {}).get(key) for key in block.keys]
                # A week in which the usual time is a last resort looks for a better one.
                if all(slots) and (resort or not self.last_resort(slots)):
                    place(slots)
        size = need.lessons_per_day
        while left > 0:
            before = left
            options = [
                [days.slots.get(day, {}).get(key) for key in block.keys]
                for day in dates
                if not used.get(day)
                for block in _blocks(days, day.weekday(), min(size, left))
            ]
            for slots in sorted(
                (row for row in options if all(row)),
                key=lambda row: (self.last_resort(row), *_cost(row)),
            ):
                place(slots)
                if left < before:
                    break
            if left < before:
                continue
            if min(size, left) == 1:
                break
            size = 1
        if left > 0:
            self.missing[need.sentence] += left * days.lesson_minutes

    def pairs(self, need, days, day, keys, key) -> bool:
        """Whether ``key`` makes a double lesson with the only one of the day."""
        if need.lessons_per_day != 2 or len(keys) != 1:
            return False
        pair = tuple(sorted((keys[0], key)))
        return any(block.keys == pair for block in _blocks(days, day.weekday(), 2))


def _blocks(days: _Days, weekday: int, size: int) -> list[_Block]:
    keys = days.grid.get(weekday, [])
    if size == 1:
        return [_Block(weekday, (key,)) for key in keys]
    return [
        _Block(weekday, (first, second))
        for first, second in pairwise(keys)
        if first[1] <= second[0]
    ]


def _cost(slots: Sequence[_Slot]) -> tuple[int, int, date, _Key]:
    positions = [slot.position for slot in slots]
    return (
        sum(slot.marks for slot in slots),
        min(positions),
        slots[0].period.school_date,
        slots[0].key,
    )


def _pattern(
    planner: _Planner,
    need: StudentGroupNeed,
    days: _Days,
    by_week: Mapping[_Week, Sequence[date]],
    per_week: int,
) -> tuple[tuple[_Block, ...], bool]:
    """The weekly pattern that is free in the most weeks, then with the lowest cost.

    A pattern without a last resort always comes before one that uses them; the flag
    says which of the two it is.
    """
    free: dict[tuple[int, _Key], dict[_Week, _Slot]] = defaultdict(dict)
    for rows in days.slots.values():
        for key, slot in rows.items():
            if planner.fits(need, slot):
                free[(slot.weekday, key)][slot.week] = slot
    bits = {week: 1 << index for index, week in enumerate(sorted(by_week))}

    def candidates(size: int, resort: bool) -> list[tuple[_Block, int, tuple[int, int]]]:
        found = []
        for weekday in sorted(days.grid):
            for block in _blocks(days, weekday, size):
                rows = [free.get((weekday, key), {}) for key in block.keys]
                weeks = set(rows[0]).intersection(*rows)
                if not resort:
                    weeks = {
                        week
                        for week in weeks
                        if not planner.last_resort([row[week] for row in rows])
                    }
                if weeks:
                    marks = sum(row[week].marks for row in rows for week in weeks)
                    position = min(row[week].position for row in rows for week in weeks)
                    mask = sum(bits.get(week, 0) for week in weeks)
                    found.append((block, mask, (marks, position)))
        return found

    choices = [{size: candidates(size, resort) for size in (1, 2)} for resort in (False, True)]
    options = choices[-1]
    pairs = per_week // 2 if need.lessons_per_day == 2 and options[2] else 0
    sizes = [2] * pairs + [1] * (per_week - 2 * pairs)
    weekdays = {block.weekday for block, _, _ in options[1]}
    sizes = sizes[: len(weekdays)]
    while sizes:
        for resort, options in enumerate(choices):
            best = _best_blocks(options, sizes, sum(bits.values()))
            if best:
                return best, bool(resort)
        sizes.pop()
    return (), False


def _best_blocks(options, sizes: Sequence[int], every_week: int) -> tuple[_Block, ...]:
    """Branch and bound: weeks only go down and costs only go up as blocks are added."""
    best: tuple[int, tuple[int, int], tuple[_Block, ...]] = (-1, (0, 0), ())

    def extend(start: int, mask: int, cost: tuple[int, int], chosen: tuple) -> None:
        nonlocal best
        weeks = mask.bit_count()
        if weeks < best[0] or (weeks == best[0] and cost >= best[1]):
            return
        if len(chosen) == len(sizes):
            best = (weeks, cost, chosen)
            return
        size = sizes[len(chosen)]
        # Equal sizes are interchangeable: only in increasing order.
        if chosen and sizes[len(chosen) - 1] != size:
            start = 0
        for index in range(start, len(options[size])):
            block, block_mask, (marks, position) = options[size][index]
            if any(row.weekday == block.weekday for row in chosen):
                continue
            extend(
                index + 1,
                mask & block_mask,
                (cost[0] + marks, cost[1] + position),
                (*chosen, block),
            )

    extend(0, every_week, (0, 0), ())
    return best[2]


def with_group_missing(snapshot: PlanningSnapshot, source: PlanningSnapshot) -> PlanningSnapshot:
    """What the generation in ``source`` could not place, on a snapshot of its chosen lessons."""
    rules = source.school_rules
    if rules is None or not rules.group_missing:
        return snapshot
    return replace(
        snapshot,
        school_rules=replace(
            snapshot.school_rules or SchoolRuleSet(), group_missing=rules.group_missing
        ),
    )


def _need_of(lesson: GroupLesson) -> StudentGroupNeed:
    """A group that is not planned any more: its lessons already given stay as facts."""
    return StudentGroupNeed(
        group_id=lesson.group_id,
        teacher_id=lesson.teacher_id,
        room_id=lesson.room_id,
        sentence="Aula de grupo",
        weekly_minutes=0,
        lessons_per_day=1,
        starts_on=None,
        ends_on=None,
        subject_id=None,
        classes=tuple(GroupClass(row) for row in lesson.class_ids),
    )


def _fact_slot(planner: _Planner, need: StudentGroupNeed, lesson: GroupLesson) -> _Slot:
    """A lesson that is already decided, as it is, with the linked units of today."""
    day = lesson.period.school_date
    time_ = lesson.period.start_local, lesson.period.end_local
    linked = {}
    usable = planner.usable_units(need)
    for row in need.classes:
        units = usable[row.class_id]
        if units and row.class_id in lesson.class_ids:
            building = planner.snapshot.grid_building_for_class_on(row.class_id, day)
            own = planner.grid_on(building, day).get(time_, lesson.period)
            linked.setdefault(units, (own, row.pin_sentence or need.sentence))
    rows = tuple((key, own, sentence) for key, (own, sentence) in linked.items())
    return _Slot(lesson.period, lesson.class_ids, rows)


def plan_groups(
    snapshot: PlanningSnapshot,
    needs: Sequence[StudentGroupNeed],
    periods: tuple[Period, ...],
    published: Sequence[GroupLesson] = (),
    chosen: Sequence[GroupLesson] | None = None,
) -> PlanningSnapshot:
    """Choose the group lessons; a school without groups keeps the same snapshot.

    ``chosen`` are lessons already chosen, by a generation: they become the facts as
    they are, whatever the clock says now, and nothing else is chosen or missing.
    """
    if chosen is None:
        if not needs and not any(
            is_physically_protected(snapshot, row.period) for row in published
        ):
            return snapshot
    elif not chosen:
        return snapshot
    planner = _Planner(snapshot, periods)
    needs = sorted(needs, key=lambda row: row.group_id)
    movable: dict[int, list[GroupLesson]] = defaultdict(list)
    by_id = {row.group_id: row for row in needs}

    def keep(lesson: GroupLesson) -> None:
        need = by_id.get(lesson.group_id) or _need_of(lesson)
        # As it was chosen, even if the group changed since.
        fact = replace(need, teacher_id=lesson.teacher_id, room_id=lesson.room_id)
        planner.take(fact, _fact_slot(planner, fact, lesson))

    if chosen is not None:
        for lesson in chosen:
            keep(lesson)
        return _with_facts(planner)
    for lesson in sorted(published, key=lambda row: (row.period.start_utc, row.group_id)):
        if is_physically_protected(snapshot, lesson.period):
            keep(lesson)
        elif lesson.group_id in by_id:
            movable[lesson.group_id].append(lesson)
    days = {row.group_id: planner.days_of(row) for row in needs}
    free = {row.group_id: planner.free_slots(row, days[row.group_id]) for row in needs}
    for need in sorted(needs, key=lambda row: (free[row.group_id], row.group_id)):
        planner.choose(need, days[need.group_id], movable[need.group_id])
        planner.report_split_lessons(need)
    return _with_facts(planner)


def _with_facts(planner: _Planner) -> PlanningSnapshot:
    snapshot, rules = planner.snapshot, planner.rules
    lessons: list[GroupLesson] = []
    pins: list[Pin] = []
    blocks: list[AssignmentBlock] = []
    meetings: list[TeacherMeeting] = []
    busy_rooms: list[Unavailability] = []
    given: list[tuple[int, tuple[int, ...], date, int]] = []
    subject_times: list[tuple[int | None, Period]] = []
    for day in sorted(planner.taken):
        for need, slot in sorted(
            planner.taken[day], key=lambda row: (row[1].period.start_utc, row[0].group_id)
        ):
            period = slot.period
            lessons.append(
                GroupLesson(need.group_id, need.teacher_id, need.room_id, period, slot.class_ids)
            )
            pins += [Pin(units, (own,), 1, None, sentence) for units, own, sentence in slot.linked]
            blocks += _blocks_of(planner, need, slot)
            meetings.append(
                TeacherMeeting(need.teacher_id, day, period.start_local, period.end_local)
            )
            if need.room_id not in snapshot.shared_room_ids:
                busy_rooms.append(
                    Unavailability.physical(UnavailableResource.ROOM, need.room_id, period)
                )
            given.append((need.teacher_id, slot.class_ids, day, period.duration_minutes))
            subject_times.append((need.subject_id, replace(period, building_id=None)))
    school_rules = replace(
        rules,
        group_lessons=tuple(lessons),
        group_missing=tuple(sorted(planner.missing.items())),
        pins=(*rules.pins, *pins),
        assignment_blocks=(*rules.assignment_blocks, *blocks),
        simultaneous_limits=tuple(
            replace(
                limit,
                given=(
                    *limit.given,
                    *(
                        period
                        for subject_id, period in subject_times
                        if subject_id in limit.subject_ids and period.school_date in limit.days
                    ),
                ),
            )
            for limit in rules.simultaneous_limits
        ),
        teacher_limits=remaining_limits(rules.teacher_limits, given),
    )
    return replace(
        snapshot,
        school_rules=school_rules,
        teacher_meetings=(*snapshot.teacher_meetings, *meetings),
        unavailable=(*snapshot.unavailable, *busy_rooms),
    )


def _blocks_of(planner: _Planner, need: StudentGroupNeed, slot: _Slot) -> list[AssignmentBlock]:
    """What the other lessons of the classes and of the teacher cannot use."""
    snapshot = planner.snapshot
    period = replace(slot.period, building_id=None)
    day = period.school_date
    room_building = planner.room_building(need)

    def travel(class_ids: Iterable[int]) -> int:
        return max(
            (
                planner.travel_between(room_building, snapshot.class_building_on(row, day))
                for row in class_ids
            ),
            default=0,
        )

    found = []
    for unit in snapshot.assignments:
        shared = [row for row in unit.class_ids if row in slot.class_ids]
        times: tuple[Period, ...] = ()
        if shared and unit.assignment_id not in slot.linked_ids:
            times = (_widened(period, travel(shared)),)
        elif shared:
            # Never during a lesson of this group that asks for this unit, as the other of a pair.
            asked = [
                row.period
                for other, row in planner.taken[day]
                if other.group_id == need.group_id and unit.assignment_id in row.linked_ids
            ]
            times = tuple(
                margin
                for margin in _margins(period, travel(shared))
                if not any(margin.overlaps(other) for other in asked)
            )
        elif unit.teacher_id == need.teacher_id:
            times = _margins(period, travel(unit.class_ids))
        # A published lesson that cannot move is a fact too: no block denies it.
        fixed = [
            row.period
            for row in snapshot.protected_on(day)
            if row.assignment_id == unit.assignment_id
        ]
        found += [
            AssignmentBlock(unit.assignment_id, row, None, need.sentence)
            for row in times
            if not any(row.overlaps(other) for other in fixed)
        ]
    return found
