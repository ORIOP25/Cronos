"""Canonical JSON serialization of immutable domain values.

The lab manifests and the production lifecycle both need to store and digest
the same values, so the encoding lives in the domain layer and works without
database, solver or environment access.
"""

from __future__ import annotations

import enum
import hashlib
import json
import math
from collections.abc import Mapping
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from app.scheduler.domain.calendar import Period, normalize_period
from app.scheduler.domain.candidate import (
    DEFAULT_TRAVEL_MINUTES,
    Assignment,
    CandidateSchedule,
    ClassBuildingDayRule,
    GridSlot,
    HomeRoom,
    LunchRule,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    TeacherPresenceRule,
    Unavailability,
    UnavailableResource,
    UnplacedModule,
)
from app.scheduler.domain.debt import RecoveryAllocation
from app.scheduler.domain.priorities import PriorityWeights
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice
from app.scheduler.domain.role_capacity import (
    DEFAULT_ROLE_MARGIN_PERCENT,
    DEFAULT_ROLE_WEEKS_PER_YEAR,
    ProtectedRoleSlot,
    TeacherMeeting,
    TeacherRole,
)
from app.scheduler.domain.rule_primitives import SchoolRuleSet


def time_token(value: time) -> str:
    return value.strftime("%H:%M")


class SchedulerSerializationError(ValueError):
    pass


# Values that JSON keeps as they are. Subclasses, such as enums, take the full path.
_PLAIN_TYPES = frozenset({str, int, bool, type(None)})


def canonical_json_value(value: Any) -> Any:
    """Normalize a value into plain JSON types with a deterministic ordering."""
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise SchedulerSerializationError("Scheduler snapshots require finite numbers.")
        return value
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, enum.Enum):
        return canonical_json_value(value.value)
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {
            str(key): item if type(item) in _PLAIN_TYPES else canonical_json_value(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        return [
            item if type(item) in _PLAIN_TYPES else canonical_json_value(item) for item in value
        ]
    if isinstance(value, (set, frozenset)):
        return sorted((canonical_json_value(item) for item in value), key=canonical_json)
    raise SchedulerSerializationError(
        f"Unsupported scheduler snapshot value: {type(value).__name__}."
    )


def canonical_json(payload: Any) -> str:
    return json.dumps(
        canonical_json_value(payload),
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def payload_digest(payload: Any) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def period_to_dict(period: Period) -> list[Any]:
    payload: list[Any] = [
        period.school_date.isoformat(),
        time_token(period.start_local),
        time_token(period.end_local),
        period.timezone_name,
    ]
    if period.building_id is not None:
        payload.append(period.building_id)
    return payload


def period_from_dict(data: list[Any]) -> Period:
    return normalize_period(
        date.fromisoformat(data[0]),
        time.fromisoformat(data[1]),
        time.fromisoformat(data[2]),
        data[3],
        building_id=data[4] if len(data) > 4 else None,
    )


def _classes_token(class_ids: tuple[int, ...] | None) -> Any:
    """One class keeps the legacy scalar so a school without joints keeps its digest."""
    if class_ids is None:
        return None
    if len(class_ids) == 1:
        return class_ids[0]
    return list(class_ids)


def _classes_from_token(token: Any) -> tuple[int, ...] | None:
    if token is None:
        return None
    if isinstance(token, int):
        return (token,)
    return tuple(token)


def lesson_to_dict(lesson: ScheduledLesson) -> list[Any]:
    return [
        lesson.lesson_id,
        lesson.assignment_id,
        period_to_dict(lesson.period),
        lesson.room_id,
        lesson.credit_minutes,
        sorted([row.module_id, row.offset_minutes, row.credit_minutes] for row in lesson.slices),
        lesson.source_lesson_id,
        lesson.teacher_id,
        _classes_token(lesson.class_ids),
    ]


def lesson_from_dict(data: list[Any]) -> ScheduledLesson:
    return ScheduledLesson(
        lesson_id=data[0],
        assignment_id=data[1],
        period=period_from_dict(data[2]),
        room_id=data[3],
        credit_minutes=data[4],
        slices=tuple(ModuleSlice(data[0], row[0], row[1], row[2]) for row in data[5]),
        source_lesson_id=data[6],
        teacher_id=data[7],
        class_ids=_classes_from_token(data[8]),
    )


def candidate_to_dict(candidate: CandidateSchedule) -> dict[str, Any]:
    payload: dict[str, Any] = {"lessons": [lesson_to_dict(lesson) for lesson in candidate.lessons]}
    if candidate.unplaced:
        payload["unplaced"] = sorted(
            [entry.assignment_id, entry.module_id, entry.minutes]
            + ([] if entry.cause_detail is None else [entry.cause_detail])
            for entry in candidate.unplaced
        )
    return payload


def candidate_from_dict(data: Mapping[str, Any]) -> CandidateSchedule:
    return CandidateSchedule(
        tuple(lesson_from_dict(row) for row in data["lessons"]),
        unplaced=tuple(UnplacedModule(*row) for row in data.get("unplaced", ())),
    )


def candidate_digest(candidate: CandidateSchedule) -> str:
    return payload_digest(candidate_to_dict(candidate))


def _unavailability_to_dict(row: Unavailability) -> list[Any]:
    return [row.resource_type.value, row.resource_id, period_to_dict(row.period)]


def _unavailability_from_dict(data: list[Any]) -> Unavailability:
    return Unavailability(UnavailableResource(data[0]), data[1], period_from_dict(data[2]))


def _assignment_to_dict(row: Assignment) -> dict[str, Any]:
    """A single-class unit keeps the legacy scalar so its digest does not move."""
    payload: dict[str, Any] = {
        "assignment_id": row.assignment_id,
        "subject_id": row.subject_id,
        "teacher_id": row.teacher_id,
        "eligible_room_ids": sorted(row.eligible_room_ids),
        "modules": [
            [module.module_id, module.sequence, module.required_minutes] for module in row.modules
        ],
    }
    if len(row.class_ids) == 1:
        payload["class_id"] = row.class_ids[0]
    else:
        payload["class_ids"] = list(row.class_ids)
    if row.needs_special_room:
        payload["needs_special_room"] = True
    return payload


def _assignment_from_dict(row: Mapping[str, Any]) -> Assignment:
    class_ids = tuple(row["class_ids"]) if "class_ids" in row else (row["class_id"],)
    return Assignment(
        assignment_id=row["assignment_id"],
        class_ids=class_ids,
        subject_id=row["subject_id"],
        teacher_id=row["teacher_id"],
        eligible_room_ids=frozenset(row["eligible_room_ids"]),
        modules=tuple(
            ModuleRequirement(module[0], module[1], module[2]) for module in row["modules"]
        ),
        needs_special_room=row.get("needs_special_room", False),
    )


def snapshot_to_dict(snapshot: PlanningSnapshot) -> dict[str, Any]:
    """Complete snapshot payload, sufficient to revalidate a stored candidate."""
    payload: dict[str, Any] = {
        "strategy": snapshot.strategy.value,
        "origin": snapshot.origin.isoformat(),
        "preferred_end_date": snapshot.preferred_end_date.isoformat(),
        "hard_end_date": snapshot.hard_end_date.isoformat(),
        "timezone_name": snapshot.timezone_name,
        "grid_slots": [
            [slot.day_of_week, time_token(slot.start_local), time_token(slot.end_local)]
            + ([] if slot.building_id is None else [slot.building_id])
            for slot in snapshot.grid_slots
        ],
        "assignments": [_assignment_to_dict(row) for row in snapshot.assignments],
        "executed_minutes": [
            [assignment_id, sorted([module_id, minutes] for module_id, minutes in rows.items())]
            for assignment_id, rows in sorted(snapshot.executed_minutes.items())
        ],
        "blocked_dates": sorted(day.isoformat() for day in snapshot.blocked_dates),
        "unavailable": [_unavailability_to_dict(row) for row in snapshot.unavailable],
        "soft_unavailable": [_unavailability_to_dict(row) for row in snapshot.soft_unavailable],
        "protected_lessons": [lesson_to_dict(row) for row in snapshot.protected_lessons],
        "baseline_lessons": [lesson_to_dict(row) for row in snapshot.baseline_lessons],
        "protected_dates": sorted(day.isoformat() for day in snapshot.protected_dates),
        "now_utc": None if snapshot.now_utc is None else snapshot.now_utc.isoformat(),
        "reservations": [
            [row.version_id, row.lesson_id, row.claim_id, row.minutes]
            for row in snapshot.reservations
        ],
        "open_debt_minutes": sorted(
            [claim_id, minutes] for claim_id, minutes in snapshot.open_debt_minutes.items()
        ),
        "claim_assignments": sorted(
            [claim_id, assignment_id]
            for claim_id, assignment_id in snapshot.claim_assignments.items()
        ),
        "active_version_id": snapshot.active_version_id,
        "lunch_rule": None
        if snapshot.lunch_rule is None
        else [
            time_token(snapshot.lunch_rule.window_start),
            time_token(snapshot.lunch_rule.window_end),
            snapshot.lunch_rule.minimum_minutes,
        ],
    }
    if snapshot.priority_weights is not None:
        payload["priority_weights"] = snapshot.priority_weights.to_dict()
    if snapshot.class_blocked_dates:
        payload["class_blocked_dates"] = {
            str(class_id): sorted(day.isoformat() for day in days)
            for class_id, days in sorted(snapshot.class_blocked_dates.items())
        }
    if snapshot.reserved_lesson_ids:
        payload["reserved_lesson_ids"] = sorted(snapshot.reserved_lesson_ids)
    if snapshot.inactive_teacher_ids:
        payload["inactive_teacher_ids"] = sorted(snapshot.inactive_teacher_ids)
    if snapshot.class_building_ids:
        payload["class_building_ids"] = sorted(
            [class_id, building_id] for class_id, building_id in snapshot.class_building_ids.items()
        )
    if snapshot.class_building_days:
        payload["class_building_days"] = [
            [
                row.class_id,
                row.weekday,
                row.building_id,
                None if row.valid_from is None else row.valid_from.isoformat(),
                None if row.valid_until is None else row.valid_until.isoformat(),
            ]
            for row in snapshot.class_building_days
        ]
    if snapshot.room_building:
        payload["room_building"] = sorted(
            [room_id, building_id] for room_id, building_id in snapshot.room_building.items()
        )
    if snapshot.building_grid:
        payload["building_grid"] = sorted(
            [building_id, grid_building_id]
            for building_id, grid_building_id in snapshot.building_grid.items()
        )
    if snapshot.shared_room_ids:
        payload["shared_room_ids"] = sorted(snapshot.shared_room_ids)
    if snapshot.travel_minutes != DEFAULT_TRAVEL_MINUTES:
        payload["travel_minutes"] = snapshot.travel_minutes
    if snapshot.role_weeks_per_year != DEFAULT_ROLE_WEEKS_PER_YEAR:
        payload["role_weeks_per_year"] = snapshot.role_weeks_per_year
    if snapshot.role_margin_percent != DEFAULT_ROLE_MARGIN_PERCENT:
        payload["role_margin_percent"] = snapshot.role_margin_percent
    if snapshot.teacher_roles:
        payload["teacher_roles"] = [
            [row.teacher_id, row.role_type_id, row.annual_minutes, row.protected]
            for row in snapshot.teacher_roles
        ]
    if snapshot.protected_role_slots:
        payload["protected_role_slots"] = [
            [
                row.teacher_id,
                row.weekday,
                time_token(row.start_local),
                time_token(row.end_local),
                row.week,
                None if row.alternation_start is None else row.alternation_start.isoformat(),
            ]
            for row in snapshot.protected_role_slots
        ]
    if snapshot.teacher_meetings:
        payload["teacher_meetings"] = [
            [
                row.teacher_id,
                row.school_date.isoformat(),
                time_token(row.start_local),
                time_token(row.end_local),
                row.role_type_id,
            ]
            for row in snapshot.teacher_meetings
        ]
    if snapshot.precedences:
        payload["precedences"] = [list(edge) for edge in snapshot.precedences]
    if snapshot.claim_classes:
        payload["claim_classes"] = sorted(
            [claim_id, class_id] for claim_id, class_id in snapshot.claim_classes.items()
        )
    if snapshot.teacher_presence:
        payload["teacher_presence"] = [
            [row.teacher_id, row.lunch_required, row.minimum_minutes, row.max_gap_minutes]
            for row in snapshot.teacher_presence
        ]
    if snapshot.teacher_lunch_days:
        payload["teacher_lunch_days"] = sorted(
            [teacher_id, day.isoformat()] for teacher_id, day in snapshot.teacher_lunch_days
        )
    if snapshot.teacher_lunch_blocks:
        payload["teacher_lunch_blocks"] = [
            _unavailability_to_dict(row) for row in snapshot.teacher_lunch_blocks
        ]
    if snapshot.role_unavailable:
        payload["role_unavailable"] = [
            _unavailability_to_dict(row) for row in snapshot.role_unavailable
        ]
    if snapshot.home_rooms:
        payload["home_rooms"] = [[row.class_id, row.room_id] for row in snapshot.home_rooms]
    if snapshot.school_rules is not None:
        payload["school_rules"] = snapshot.school_rules.to_dict()
    if snapshot.authorized_after_preferred_class_ids is not None:
        payload["authorized_after_preferred_class_ids"] = sorted(
            snapshot.authorized_after_preferred_class_ids
        )
    return payload


def snapshot_from_dict(data: Mapping[str, Any]) -> PlanningSnapshot:
    return PlanningSnapshot(
        strategy=SchedulingStrategy(data["strategy"]),
        school_rules=SchoolRuleSet.from_dict(data.get("school_rules")),
        origin=date.fromisoformat(data["origin"]),
        preferred_end_date=date.fromisoformat(data["preferred_end_date"]),
        hard_end_date=date.fromisoformat(data["hard_end_date"]),
        timezone_name=data["timezone_name"],
        grid_slots=tuple(
            GridSlot(
                row[0],
                time.fromisoformat(row[1]),
                time.fromisoformat(row[2]),
                row[3] if len(row) > 3 else None,
            )
            for row in data["grid_slots"]
        ),
        assignments=tuple(_assignment_from_dict(row) for row in data["assignments"]),
        executed_minutes={
            assignment_id: dict(rows) for assignment_id, rows in data["executed_minutes"]
        },
        blocked_dates=frozenset(date.fromisoformat(day) for day in data["blocked_dates"]),
        unavailable=tuple(_unavailability_from_dict(row) for row in data["unavailable"]),
        soft_unavailable=tuple(
            _unavailability_from_dict(row) for row in data.get("soft_unavailable", ())
        ),
        role_unavailable=tuple(
            _unavailability_from_dict(row) for row in data.get("role_unavailable", ())
        ),
        protected_lessons=tuple(lesson_from_dict(row) for row in data.get("protected_lessons", ())),
        baseline_lessons=tuple(lesson_from_dict(row) for row in data.get("baseline_lessons", ())),
        protected_dates=frozenset(date.fromisoformat(day) for day in data["protected_dates"]),
        now_utc=None if data.get("now_utc") is None else datetime.fromisoformat(data["now_utc"]),
        reservations=tuple(
            RecoveryAllocation(row[0], row[1], row[2], row[3])
            for row in data.get("reservations", ())
        ),
        open_debt_minutes=dict(data.get("open_debt_minutes", ())),
        claim_assignments=dict(data.get("claim_assignments", ())),
        precedences=tuple(tuple(edge) for edge in data.get("precedences", ())),
        claim_classes=dict(data.get("claim_classes", ())),
        active_version_id=data.get("active_version_id"),
        reserved_lesson_ids=frozenset(data.get("reserved_lesson_ids", ())),
        inactive_teacher_ids=frozenset(data.get("inactive_teacher_ids", ())),
        class_building_ids=dict(data.get("class_building_ids", ())),
        class_building_days=tuple(
            ClassBuildingDayRule(
                row[0],
                row[1],
                row[2],
                None if row[3] is None else date.fromisoformat(row[3]),
                None if row[4] is None else date.fromisoformat(row[4]),
            )
            for row in data.get("class_building_days", ())
        ),
        room_building=dict(data.get("room_building", ())),
        building_grid=dict(data.get("building_grid", ())),
        shared_room_ids=frozenset(data.get("shared_room_ids", ())),
        travel_minutes=data.get("travel_minutes", DEFAULT_TRAVEL_MINUTES),
        role_weeks_per_year=data.get("role_weeks_per_year", DEFAULT_ROLE_WEEKS_PER_YEAR),
        role_margin_percent=data.get("role_margin_percent", DEFAULT_ROLE_MARGIN_PERCENT),
        teacher_roles=tuple(
            TeacherRole(row[0], row[1], row[2], row[3] if len(row) > 3 else False)
            for row in data.get("teacher_roles", ())
        ),
        protected_role_slots=tuple(
            ProtectedRoleSlot(
                row[0],
                row[1],
                time.fromisoformat(row[2]),
                time.fromisoformat(row[3]),
                row[4],
                None if len(row) <= 5 or row[5] is None else date.fromisoformat(row[5]),
            )
            for row in data.get("protected_role_slots", ())
        ),
        teacher_meetings=tuple(
            TeacherMeeting(
                row[0],
                date.fromisoformat(row[1]),
                time.fromisoformat(row[2]),
                time.fromisoformat(row[3]),
                row[4] if len(row) > 4 else None,
            )
            for row in data.get("teacher_meetings", ())
        ),
        teacher_presence=tuple(
            TeacherPresenceRule(row[0], row[1], row[2], row[3])
            for row in data.get("teacher_presence", ())
        ),
        home_rooms=tuple(HomeRoom(row[0], row[1]) for row in data.get("home_rooms", ())),
        teacher_lunch_days=frozenset(
            (row[0], date.fromisoformat(row[1])) for row in data.get("teacher_lunch_days", ())
        ),
        teacher_lunch_blocks=tuple(
            _unavailability_from_dict(row) for row in data.get("teacher_lunch_blocks", ())
        ),
        lunch_rule=(
            None
            if data.get("lunch_rule") is None
            else LunchRule(
                window_start=time.fromisoformat(data["lunch_rule"][0]),
                window_end=time.fromisoformat(data["lunch_rule"][1]),
                minimum_minutes=data["lunch_rule"][2],
            )
        ),
        priority_weights=(
            None
            if data.get("priority_weights") is None
            else PriorityWeights({"subject_together": 0, **data["priority_weights"]})
        ),
        class_blocked_dates={
            int(class_id): frozenset(date.fromisoformat(day) for day in days)
            for class_id, days in data.get("class_blocked_dates", {}).items()
        },
        authorized_after_preferred_class_ids=(
            None
            if data.get("authorized_after_preferred_class_ids") is None
            else frozenset(data["authorized_after_preferred_class_ids"])
        ),
    )
