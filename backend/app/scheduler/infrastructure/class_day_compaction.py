"""Same-day compaction after a weighted construction (owner rules, 23 Oct 2026).

An edge lesson (the first or the last of a class day with an internal gap) moves into an
empty hour of the same classes on the same date when every hard rule still holds and the
priced cost of the classes and the teacher falls. A second pass balances the lunch turns of
each building and date as a tie-break that never pays a price or changes a room. The date
never changes, so day counts, finish dates and subject pace are unchanged by a move.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from datetime import date

import structlog

from app.scheduler.domain.block_gate import BlockGate
from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    GridSlot,
    PlanningSnapshot,
    ScheduledLesson,
    UnavailableResource,
    continuous_break_minutes,
    day_timeline,
)
from app.scheduler.domain.candidate_validation import lesson_violations, validate_candidate
from app.scheduler.domain.capacity import available_rooms
from app.scheduler.domain.class_day_gaps import class_day_excess_cost, class_day_excess_minutes
from app.scheduler.domain.class_day_shape import day_reasons
from app.scheduler.domain.pins import is_pinned
from app.scheduler.domain.priorities import PRIORITY_MULTIPLIERS, UNIT_COSTS, PriorityWeights
from app.scheduler.domain.priority_metrics import (
    _preference_minutes,
    _valid_lunch_turns,
    subject_together_day_measure,
)
from app.scheduler.domain.priority_value import _gap_minutes, _local_interval
from app.scheduler.domain.subject_gate import SubjectGate
from app.scheduler.domain.teacher_presence import PresenceLesson, teacher_day_complies
from app.scheduler.domain.travel import (
    class_may_attend,
    class_travel_applies,
    lesson_building,
    option_building,
    teacher_day_lunch_complies,
    travel_options_for_placements,
    travel_violation_for_placements,
)
from app.scheduler.infrastructure.class_hour_gate import ClassHourGate
from app.scheduler.infrastructure.construction_support import _slots_by_day

logger = structlog.get_logger(__name__)

CLASS = "class"
TEACHER = "teacher"
ROOM = "room"


def compact_class_days(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    weights: PriorityWeights,
    *,
    moves_are_changes: bool = False,
) -> CandidateSchedule:
    """Return the candidate with its class days compacted, or the input when that is invalid.

    An update passes ``moves_are_changes``: each move then also pays the update_stability
    price of one changed lesson, so a move must gain more than that price.
    """
    compacted = _Compaction(snapshot, candidate, weights, moves_are_changes).run()
    if compacted is candidate:
        return candidate
    report = validate_candidate(snapshot, compacted)
    if report.valid:
        return compacted
    logger.warning(
        "class_day_compaction_fallback",
        reasons=[row.message for row in report.violations[:3]],
    )
    return candidate


class _Compaction:
    def __init__(
        self,
        snapshot: PlanningSnapshot,
        candidate: CandidateSchedule,
        weights: PriorityWeights,
        moves_are_changes: bool,
    ) -> None:
        self._snapshot = snapshot
        self._weights = weights
        self._moves_are_changes = moves_are_changes
        self._move_price = _penalty(weights, "update_stability", 1) if moves_are_changes else 0
        self._source = candidate
        self._assignments = {row.assignment_id: row for row in snapshot.assignments}
        self._protected = frozenset(row.lesson_id for row in snapshot.protected_lessons)
        self._slots = _slots_by_day(snapshot)
        self._class_travel = class_travel_applies(snapshot)
        self._gate = ClassHourGate.of(snapshot)
        self._blocks = BlockGate.of(snapshot)
        self._subjects = SubjectGate.of(snapshot)
        self._linked: defaultdict[int, set[int]] = defaultdict(set)
        for source, target in snapshot.precedences:
            self._linked[source].add(target)
            self._linked[target].add(source)
        self._lessons: dict[int, ScheduledLesson] = {}
        # (kind, resource id, date) -> {lesson id: local interval in minutes}
        self._occupancy: defaultdict[tuple[str, int, date], dict[int, tuple[int, int]]] = (
            defaultdict(dict)
        )
        # (assignment id, date) -> local intervals, which tell whether a pin needs a lesson
        self._booked: defaultdict[tuple[int, date], list[tuple[int, int]]] = defaultdict(list)
        self._moved = False
        for lesson in candidate.lessons:
            self._lessons[lesson.lesson_id] = lesson
            self._index(lesson)

    def run(self) -> CandidateSchedule:
        """Apply the best improving move per class day until no class day improves."""
        improved = True
        while improved:
            improved = False
            for key in self._class_days_with_gaps():
                while (move := self._best_move(key)) is not None:
                    self._apply(*move)
                    improved = True
        # A tie-break never moves a published lesson.
        if not self._moves_are_changes:
            self._balance_lunch_turns()
        if not self._moved:
            return self._source
        return CandidateSchedule(
            tuple(self._lessons[row.lesson_id] for row in self._source.lessons),
            unplaced=self._source.unplaced,
        )

    def _balance_lunch_turns(self) -> None:
        """Move lessons to the least used lunch turn of their building and date."""
        rules = self._snapshot.school_rules
        class_hours = rules.class_hours if rules is not None else None
        if class_hours is None:
            return
        groups: defaultdict[tuple[int | None, date], list[int]] = defaultdict(list)
        for kind, class_id, school_date in list(self._occupancy):
            if kind != CLASS or not self._occupancy[(kind, class_id, school_date)]:
                continue
            building = self._snapshot.class_building_on(class_id, school_date)
            if len(class_hours.turns_for(building)) >= 2:
                groups[(building, school_date)].append(class_id)
        for building, school_date in sorted(
            groups, key=lambda key: (key[1], key[0] is not None, key[0] or 0)
        ):
            self._balance_building_day(
                school_date,
                sorted(groups[(building, school_date)]),
                class_hours.turns_for(building),
            )

    def _balance_building_day(self, school_date: date, classes: list[int], turns) -> None:
        intervals_by_class = {
            class_id: tuple(self._occupancy[(CLASS, class_id, school_date)].values())
            for class_id in classes
        }
        valid_turns = {
            class_id: _valid_lunch_turns(turns, intervals_by_class[class_id])
            for class_id in classes
        }
        counts = [0] * len(turns)
        choices: dict[int, int] = {}
        for class_id in classes:
            valid = valid_turns[class_id]
            if not valid:
                continue
            choice = min(valid, key=lambda index: (counts[index], index))
            choices[class_id] = choice
            counts[choice] += 1
        for class_id in classes:
            valid = valid_turns[class_id]
            if len(valid) != 1:
                continue
            current_turn = valid[0]
            low_turn = min(range(len(counts)), key=lambda index: (counts[index], index))
            if counts[current_turn] - counts[low_turn] < 2:
                continue
            overlapping = [
                lesson_id
                for lesson_id, interval in self._occupancy[(CLASS, class_id, school_date)].items()
                if _overlaps(interval, turns[low_turn])
            ]
            if len(overlapping) != 1:
                continue
            lesson_id = overlapping[0]
            lesson = self._lessons[lesson_id]
            assignment = self._assignments[lesson.assignment_id]
            grid_building = self._snapshot.grid_building_for_class_on(class_id, school_date)
            turn_start, turn_end = turns[current_turn]
            targets = sorted(
                (
                    slot
                    for slot in self._slots.get(school_date.weekday(), ())
                    if slot.building_id in (None, grid_building)
                    and turn_start <= _minutes(slot.start_local)
                    and _minutes(slot.end_local) <= turn_end
                ),
                key=lambda slot: (
                    _minutes(slot.start_local),
                    _minutes(slot.end_local),
                    slot.building_id or 0,
                ),
            )
            for slot in targets:
                move = self._evaluate(lesson_id, slot)
                if move is None:
                    continue
                cost, _identity, moved = move
                if cost > 0 or moved.room_id != lesson.room_id:
                    continue
                if self._apply_balance_move(
                    lesson_id,
                    moved,
                    assignment,
                    turns,
                    counts,
                    choices,
                    valid_turns,
                ):
                    break

    def _apply_balance_move(
        self,
        lesson_id: int,
        moved: ScheduledLesson,
        assignment: Assignment,
        turns,
        counts: list[int],
        choices: dict[int, int],
        valid_turns: dict[int, tuple[int, ...]],
    ) -> bool:
        school_date = moved.period.school_date
        new_interval = _local_interval(moved.period)
        affected = [class_id for class_id in assignment.class_ids if class_id in valid_turns]
        tentative = list(counts)
        for class_id in affected:
            old_choice = choices.get(class_id)
            if old_choice is not None:
                tentative[old_choice] -= 1
        candidate_valid: dict[int, tuple[int, ...]] = {}
        for class_id in affected:
            intervals = [
                new_interval if other_id == lesson_id else interval
                for other_id, interval in self._occupancy[(CLASS, class_id, school_date)].items()
            ]
            candidate_valid[class_id] = _valid_lunch_turns(turns, intervals)
        candidate_choices: dict[int, int] = {}
        for class_id in sorted(affected):
            valid = candidate_valid[class_id]
            if not valid:
                continue
            choice = min(valid, key=lambda index: (tentative[index], index))
            tentative[choice] += 1
            candidate_choices[class_id] = choice
        if max(tentative) - min(tentative) >= max(counts) - min(counts):
            return False
        self._apply(lesson_id, moved)
        counts[:] = tentative
        for class_id in affected:
            valid_turns[class_id] = candidate_valid[class_id]
            if class_id in candidate_choices:
                choices[class_id] = candidate_choices[class_id]
            else:
                choices.pop(class_id, None)
        return True

    def _class_days_with_gaps(self) -> list[tuple[int, date]]:
        gaps = {}
        for kind, class_id, school_date in self._occupancy:
            if kind == CLASS:
                intervals = self._intervals(CLASS, class_id, school_date)
                gap = self._gap(CLASS, class_id, school_date, intervals)
                if gap > 0:
                    gaps[(class_id, school_date)] = gap
        # Most excess gap first, then date and class, so the order is deterministic.
        return sorted(gaps, key=lambda key: (-gaps[key], key[1], key[0]))

    def _best_move(self, key: tuple[int, date]):
        class_id, school_date = key
        intervals = self._occupancy[(CLASS, class_id, school_date)]
        if len(intervals) < 2:
            return None
        ordered = sorted(intervals, key=lambda lesson_id: intervals[lesson_id])
        first_start = intervals[ordered[0]][0]
        last_start = intervals[ordered[-1]][0]
        occupied = set(intervals.values())
        targets = [
            slot
            for slot in self._slots.get(school_date.weekday(), ())
            if first_start < _minutes(slot.start_local) < last_start
            and (_minutes(slot.start_local), _minutes(slot.end_local)) not in occupied
        ]
        best = None
        for lesson_id in {ordered[0], ordered[-1]}:
            for slot in targets:
                move = self._evaluate(lesson_id, slot)
                if move is not None and (best is None or move[0] < best[0]):
                    best = move
        return None if best is None or best[0] >= 0 else (best[1], best[2])

    def _evaluate(self, lesson_id: int, slot: GridSlot):
        """Return (cost change, lesson id, moved lesson) when the move is feasible, else None."""
        if lesson_id in self._protected:
            return None
        lesson = self._lessons[lesson_id]
        if is_pinned(self._snapshot, self._booked, lesson.assignment_id, lesson.period):
            return None
        if lesson.period.duration_minutes != slot.duration_minutes:
            return None
        assignment = self._assignments[lesson.assignment_id]
        school_date = lesson.period.school_date
        grid_building = self._snapshot.grid_building_for_class_on(
            assignment.class_ids[0], school_date
        )
        period = normalize_period(
            school_date,
            slot.start_local,
            slot.end_local,
            lesson.period.timezone_name,
            building_id=grid_building,
        )
        new_interval = _local_interval(period)
        room_id = self._free_room(lesson, assignment, period)
        if room_id is None:
            return None
        building = option_building(self._snapshot, assignment, room_id, period)
        if not self._feasible(lesson, assignment, period, new_interval, building):
            return None
        moved = replace(lesson, period=period, room_id=room_id)
        if lesson_violations(
            self._snapshot, moved, assignments=self._assignments, protected_ids=self._protected
        ):
            return None
        if self._class_excess_worsened(lesson, assignment, new_interval):
            return None
        gap_change, evitar_change = self._teacher_change(lesson, moved, assignment)
        if gap_change > 0 or evitar_change > 0:
            return None
        cost = self._cost_change(lesson, moved, assignment) + self._move_price
        return (cost, lesson_id, moved)

    def _class_excess_worsened(
        self, lesson: ScheduledLesson, assignment: Assignment, new_interval: tuple[int, int]
    ) -> bool:
        """A joint move never gives any member class more excess gap minutes that day."""
        school_date = lesson.period.school_date
        return any(
            class_day_excess_minutes(
                self._gap(
                    CLASS,
                    class_id,
                    school_date,
                    self._intervals_after(CLASS, class_id, lesson, new_interval),
                )
            )
            > class_day_excess_minutes(
                self._gap(
                    CLASS, class_id, school_date, self._intervals(CLASS, class_id, school_date)
                )
            )
            for class_id in assignment.class_ids
        )

    def _teacher_change(
        self, lesson: ScheduledLesson, moved: ScheduledLesson, assignment: Assignment
    ) -> tuple[int, int]:
        """Gap and Evitar minutes the moved lesson adds to its teacher; zero or less is safe."""
        school_date = lesson.period.school_date
        teacher_id = _teacher_for(lesson, assignment)
        new_interval = _local_interval(moved.period)
        before = self._intervals(TEACHER, teacher_id, school_date)
        after = self._intervals_after(TEACHER, teacher_id, lesson, new_interval)
        gap_change = self._gap(TEACHER, teacher_id, school_date, after) - self._gap(
            TEACHER, teacher_id, school_date, before
        )
        evitar_before = _preference_minutes(self._snapshot, assignment, lesson)[0]
        evitar_after = _preference_minutes(self._snapshot, assignment, moved)[0]
        return gap_change, evitar_after - evitar_before

    def _teacher_day_placements(
        self, teacher_id: int, school_date: date, lesson_id: int, replacement
    ):
        placements = []
        for other_id in self._occupancy[(TEACHER, teacher_id, school_date)]:
            if other_id == lesson_id:
                placements.append(replacement)
            else:
                other = self._lessons[other_id]
                placements.append((other.period, lesson_building(self._snapshot, other)))
        return placements

    def _feasible(
        self,
        lesson: ScheduledLesson,
        assignment: Assignment,
        period,
        new_interval: tuple[int, int],
        building: int | None,
    ) -> bool:
        school_date = period.school_date
        teacher_id = _teacher_for(lesson, assignment)
        if not self._blocks_kept(lesson, assignment, period):
            return False
        if not self._subjects_kept(lesson, assignment, period):
            return False
        for kind, identity in self._resources(lesson, assignment):
            if self._hard_blocked(kind, identity, period):
                return False
            if any(
                _overlaps(interval, new_interval)
                for other, interval in self._occupancy[(kind, identity, school_date)].items()
                if other != lesson.lesson_id
            ):
                return False
        if not self._order_kept(lesson, assignment, new_interval):
            return False
        placements = self._teacher_day_placements(
            teacher_id, school_date, lesson.lesson_id, (period, building)
        )
        if travel_violation_for_placements(self._snapshot, placements) is not None:
            return False
        if self._class_travel and not self._class_travel_kept(lesson, assignment, period, building):
            return False
        for kind, identity in self._resources(lesson, assignment):
            if not self._lunch_kept(kind, identity, lesson, new_interval, placements):
                return False
        return self._presence_kept(lesson, teacher_id, new_interval, placements)

    def _class_travel_kept(
        self,
        lesson: ScheduledLesson,
        assignment: Assignment,
        period,
        building: int | None,
    ) -> bool:
        """Every class of the moved lesson still has its travel time that day."""
        return all(
            class_may_attend(
                self._snapshot,
                class_id,
                period,
                building,
                [
                    (
                        self._lessons[other].period,
                        lesson_building(self._snapshot, self._lessons[other]),
                    )
                    for other in self._occupancy[(CLASS, class_id, period.school_date)]
                    if other != lesson.lesson_id
                ],
            )
            for class_id in assignment.class_ids
        )

    def _subjects_kept(self, lesson: ScheduledLesson, assignment: Assignment, period) -> bool:
        """The moved lesson keeps every module hold and simultaneous limit."""
        gate = self._subjects
        if gate is None:
            return True
        fact = lesson.lesson_id in self._protected
        gate.add(assignment.assignment_id, lesson.period, -1, fact=fact)
        refused = gate.refuses(assignment, period)
        gate.add(assignment.assignment_id, lesson.period, fact=fact)
        return not refused

    def _blocks_kept(self, lesson: ScheduledLesson, assignment: Assignment, period) -> bool:
        """No hard block or order limit breaks, and no block gets shorter than asked."""
        gate = self._blocks
        if gate is None:
            return True
        identity = assignment.assignment_id
        gate.add(identity, lesson.period, -1)
        refused = gate.refuses(assignment, period)
        gate.add(identity, lesson.period)
        return not refused and gate.added_short_lessons(assignment, lesson.period, period) <= 0

    def _resources(self, lesson: ScheduledLesson, assignment: Assignment):
        yield TEACHER, _teacher_for(lesson, assignment)
        for class_id in assignment.class_ids:
            yield CLASS, class_id

    def _hard_blocked(self, kind: str, identity: int, period) -> bool:
        resource = UnavailableResource.TEACHER if kind == TEACHER else UnavailableResource.CLASS
        return any(
            row.overlaps(period)
            for row in self._snapshot.hard_unavailable_on(resource, identity, period.school_date)
        )

    def _order_kept(
        self, lesson: ScheduledLesson, assignment: Assignment, new_interval: tuple[int, int]
    ) -> bool:
        """No lesson of the same or a precedence-linked assignment lies between old and new hour."""
        old_start = _local_interval(lesson.period)[0]
        low, high = sorted((old_start, new_interval[0]))
        linked = {assignment.assignment_id, *self._linked[assignment.assignment_id]}
        for class_id in assignment.class_ids:
            intervals = self._occupancy[(CLASS, class_id, lesson.period.school_date)]
            for other_id, (start, _end) in intervals.items():
                if (
                    other_id != lesson.lesson_id
                    and self._lessons[other_id].assignment_id in linked
                    and low < start < high
                ):
                    return False
        return True

    def _lunch_kept(
        self,
        kind: str,
        identity: int,
        lesson: ScheduledLesson,
        new_interval: tuple[int, int],
        placements=(),
    ) -> bool:
        if kind == TEACHER:
            return teacher_day_lunch_complies(
                self._snapshot, identity, lesson.period.school_date, placements
            )
        rule = self._snapshot.lunch_rule
        intervals = self._intervals_after(kind, identity, lesson, new_interval)
        if self._gate is not None:
            day = lesson.period.school_date
            shape, slots = self._gate.shape(identity, day)
            if day_reasons(intervals, slots, shape):
                return False
            if shape.turns:
                return True
        if rule is None:
            return True
        return continuous_break_minutes(intervals, rule) >= rule.minimum_minutes

    def _presence_kept(
        self,
        lesson: ScheduledLesson,
        teacher_id: int,
        new_interval: tuple[int, int],
        placements=(),
    ) -> bool:
        rule = next(
            (row for row in self._snapshot.teacher_presence if row.teacher_id == teacher_id),
            None,
        )
        if rule is None:
            return True
        school_date = lesson.period.school_date
        intervals = self._intervals_after(TEACHER, teacher_id, lesson, new_interval)
        lessons = [PresenceLesson(start, end, protected=False) for start, end in intervals]
        grid = tuple(
            slot.local_minutes
            for slot in day_timeline(self._slots.get(school_date.weekday(), ()), intervals)
        )
        return teacher_day_complies(
            lessons,
            rule,
            lunch_rule=self._snapshot.lunch_rule,
            grid_slots=grid,
            own_lunch=self._snapshot.teacher_lunch_intervals(teacher_id, school_date),
            extra_occupied_options=travel_options_for_placements(self._snapshot, placements),
        )

    def _free_room(self, lesson: ScheduledLesson, assignment: Assignment, period) -> int | None:
        new_interval = _local_interval(period)
        free = [
            room_id
            for room_id in available_rooms(self._snapshot, assignment, period)
            if room_id in self._snapshot.shared_room_ids
            or not any(
                _overlaps(interval, new_interval)
                for other, interval in self._occupancy[(ROOM, room_id, period.school_date)].items()
                if other != lesson.lesson_id
            )
        ]
        if lesson.room_id in free:
            return lesson.room_id
        return free[0] if free else None

    def _cost_change(
        self, lesson: ScheduledLesson, moved: ScheduledLesson, assignment: Assignment
    ) -> int:
        """Priced change of the class and teacher costs. Same-date moves keep lesson counts."""
        new_interval = _local_interval(moved.period)
        change = 0
        for class_id in assignment.class_ids:
            change += self._day_cost_change(CLASS, class_id, lesson, new_interval)
        teacher_id = _teacher_for(lesson, assignment)
        change += self._day_cost_change(TEACHER, teacher_id, lesson, new_interval)
        evitar_before = _preference_minutes(self._snapshot, assignment, lesson)
        evitar_after = _preference_minutes(self._snapshot, assignment, moved)
        change += _penalty(self._weights, "teacher_preferences", evitar_after[0] - evitar_before[0])
        change += _penalty(self._weights, "class_preferences", evitar_after[1] - evitar_before[1])
        if self._weights.subject_together > 0:
            change += _penalty(
                self._weights,
                "subject_together",
                self._subject_together_change(lesson, assignment, new_interval),
            )
        return change

    def _subject_together_change(
        self, lesson: ScheduledLesson, assignment: Assignment, new_interval: tuple[int, int]
    ) -> int:
        """A move that splits a subject pays its preference price."""
        school_date = lesson.period.school_date
        old_interval = _local_interval(lesson.period)
        change = 0
        for class_id in assignment.class_ids:
            others = [
                interval
                for other_id, interval in self._occupancy[(CLASS, class_id, school_date)].items()
                if other_id != lesson.lesson_id
                and self._lessons[other_id].assignment_id == assignment.assignment_id
            ]
            before = (*others, old_interval)
            after = (*others, new_interval)
            change += subject_together_day_measure(
                self._snapshot, assignment.assignment_id, class_id, school_date, after
            ) - subject_together_day_measure(
                self._snapshot, assignment.assignment_id, class_id, school_date, before
            )
        return change

    def _day_cost_change(
        self, kind: str, identity: int, lesson: ScheduledLesson, new_interval: tuple[int, int]
    ) -> int:
        """Gap change priced with its level, plus the excess-gap cost of a class day."""
        school_date = lesson.period.school_date
        before = self._gap(
            kind, identity, school_date, self._intervals(kind, identity, school_date)
        )
        after = self._gap(
            kind,
            identity,
            school_date,
            self._intervals_after(kind, identity, lesson, new_interval),
        )
        key = "class_gaps" if kind == CLASS else "teacher_gaps"
        change = _penalty(self._weights, key, after - before)
        if kind == CLASS:
            change += class_day_excess_cost(after) - class_day_excess_cost(before)
        return change

    def _intervals(self, kind: str, identity: int, school_date: date) -> list[tuple[int, int]]:
        return list(self._occupancy[(kind, identity, school_date)].values())

    def _intervals_after(
        self, kind: str, identity: int, lesson: ScheduledLesson, new_interval: tuple[int, int]
    ) -> list[tuple[int, int]]:
        others = self._occupancy[(kind, identity, lesson.period.school_date)]
        return [interval for other, interval in others.items() if other != lesson.lesson_id] + [
            new_interval
        ]

    def _gap(self, kind: str, identity: int, school_date: date, intervals) -> int:
        """Internal gap minutes of one resource day; a teacher's own lunch is not a gap."""
        rule = self._snapshot.lunch_rule
        own_lunch: tuple[tuple[int, int], ...] = ()
        if kind == TEACHER:
            own_lunch = self._snapshot.teacher_lunch_intervals(identity, school_date)
            if self._snapshot.lunch_waived(identity, school_date):
                rule = None
        return _gap_minutes(
            intervals,
            self._slots.get(school_date.weekday(), ()),
            rule,
            own_lunch=own_lunch,
        )

    def _apply(self, lesson_id: int, moved: ScheduledLesson) -> None:
        self._unindex(self._lessons[lesson_id])
        self._lessons[lesson_id] = moved
        self._index(moved)
        self._moved = True

    def _index(self, lesson: ScheduledLesson) -> None:
        assignment = self._assignments[lesson.assignment_id]
        if self._blocks is not None:
            self._blocks.add(
                lesson.assignment_id, lesson.period, fact=lesson.lesson_id in self._protected
            )
        if self._subjects is not None:
            self._subjects.add(
                lesson.assignment_id, lesson.period, fact=lesson.lesson_id in self._protected
            )
        for kind, identity in (*self._resources(lesson, assignment), (ROOM, lesson.room_id)):
            self._occupancy[(kind, identity, lesson.period.school_date)][lesson.lesson_id] = (
                _local_interval(lesson.period)
            )
        self._booked[(lesson.assignment_id, lesson.period.school_date)].append(
            _local_interval(lesson.period)
        )

    def _unindex(self, lesson: ScheduledLesson) -> None:
        assignment = self._assignments[lesson.assignment_id]
        if self._blocks is not None:
            self._blocks.add(
                lesson.assignment_id, lesson.period, -1, fact=lesson.lesson_id in self._protected
            )
        if self._subjects is not None:
            self._subjects.add(
                lesson.assignment_id, lesson.period, -1, fact=lesson.lesson_id in self._protected
            )
        for kind, identity in (*self._resources(lesson, assignment), (ROOM, lesson.room_id)):
            del self._occupancy[(kind, identity, lesson.period.school_date)][lesson.lesson_id]
        self._booked[(lesson.assignment_id, lesson.period.school_date)].remove(
            _local_interval(lesson.period)
        )


def _teacher_for(lesson: ScheduledLesson, assignment: Assignment) -> int:
    return lesson.teacher_id if lesson.teacher_id is not None else assignment.teacher_id


def _penalty(weights: PriorityWeights, key: str, minutes: int) -> int:
    """Priced cost of minutes of one criterion, positive when worse (T13 currency)."""
    return PRIORITY_MULTIPLIERS[getattr(weights, key)] * UNIT_COSTS[key] * minutes


def _minutes(value) -> int:
    return value.hour * 60 + value.minute


def _overlaps(first: tuple[int, int], second: tuple[int, int]) -> bool:
    return first[0] < second[1] and second[0] < first[1]
