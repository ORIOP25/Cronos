"""Published lessons that change between the active version and a proposal (W07).

Pure domain rules: no clock, database, solver or environment access. The snapshot
records the cause at each place that removes, moves or changes a published lesson;
this module compares the active published lessons with the proposal and returns the
list the school reads.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.scheduler.domain.candidate import ScheduledLesson
    from app.scheduler.domain.rule_primitives import GroupLesson

SCHOOL_CLOSED = "SCHOOL_CLOSED"
CLASS_CLOSED_OR_FCT = "CLASS_CLOSED_OR_FCT"
DAY_SWAP = "DAY_SWAP"
TEACHER_UNAVAILABLE = "TEACHER_UNAVAILABLE"
CLASS_UNAVAILABLE = "CLASS_UNAVAILABLE"
ROOM_UNAVAILABLE = "ROOM_UNAVAILABLE"
BUSY_MEETING_ROLE_OR_SUB = "BUSY_MEETING_ROLE_OR_SUB"
SCHOOL_RULE = "SCHOOL_RULE"
MODULE_HELD = "MODULE_HELD"
MODULE_RETIRED_OR_SHORTENED = "MODULE_RETIRED_OR_SHORTENED"
SUBJECT_REMOVED = "SUBJECT_REMOVED"
LESSONS_MERGED_OR_SPLIT = "LESSONS_MERGED_OR_SPLIT"
TEACHER_CHANGED = "TEACHER_CHANGED"
NEW_TEACHER_BUSY = "NEW_TEACHER_BUSY"
OTHER = "OTHER"
GROUP_ON_CLOSED_DAY = "GROUP_ON_CLOSED_DAY"

CAUSE_LABELS: dict[str, str] = {
    SCHOOL_CLOSED: "Fecho da escola",
    CLASS_CLOSED_OR_FCT: "Turma sem aulas ou em FCT",
    DAY_SWAP: "Troca de dia",
    TEACHER_UNAVAILABLE: "Professor indisponível",
    CLASS_UNAVAILABLE: "Turma indisponível",
    ROOM_UNAVAILABLE: "Sala indisponível",
    BUSY_MEETING_ROLE_OR_SUB: "Ocupado por reunião, cargo ou substituição",
    SCHOOL_RULE: "Regra da escola",
    MODULE_HELD: "Módulo adiado",
    MODULE_RETIRED_OR_SHORTENED: "Módulo retirado ou encurtado",
    SUBJECT_REMOVED: "Disciplina retirada da turma",
    LESSONS_MERGED_OR_SPLIT: "Aulas juntadas ou separadas",
    TEACHER_CHANGED: "Mudou de professor",
    NEW_TEACHER_BUSY: "Professor novo já ocupado",
    OTHER: "Outra razão",
    GROUP_ON_CLOSED_DAY: "Continua marcada num dia fechado",
}

DEFERRED_DEBT_MESSAGE = (
    "Recuperam-se depois do período publicado, com Criar aula, ou retirando semanas."
)
BUSY_ORIGINS = frozenset({"meeting", "role", "substitution"})


def cause_label(code: str) -> str:
    """The PT-PT label of a W07 cause; an unknown cause is "Outra razão"."""
    return CAUSE_LABELS.get(code, CAUSE_LABELS[OTHER])


def reason_or_other(reasons: Mapping[int, str] | None, lesson_id: int) -> str:
    """The registered cause of one lesson, or the fallback "Outra razão"."""
    code = (reasons or {}).get(lesson_id)
    return code if code in CAUSE_LABELS else OTHER


def unavailability_cause(resource_type: str, origin: str | None = None) -> str:
    """The W07 cause of an unavailability row, by its origin and resource."""
    if origin == "day_swap":
        return DAY_SWAP
    if origin == "rule":
        return SCHOOL_RULE
    if origin in BUSY_ORIGINS:
        return BUSY_MEETING_ROLE_OR_SUB
    return {
        "teacher": TEACHER_UNAVAILABLE,
        "class": CLASS_UNAVAILABLE,
        "room": ROOM_UNAVAILABLE,
    }.get(resource_type, OTHER)


def overlapping_unavailability_cause(
    rows: Iterable[tuple[str, str | None]],
) -> str | None:
    """The cause of any overlapping unavailability rows; None without a match."""
    pairs = list(rows)
    if not pairs:
        return None
    for _resource_type, origin in pairs:
        if origin == "day_swap":
            return DAY_SWAP
    for _resource_type, origin in pairs:
        if origin == "rule":
            return SCHOOL_RULE
    for _resource_type, origin in pairs:
        if origin in BUSY_ORIGINS:
            return BUSY_MEETING_ROLE_OR_SUB
    for resource_type in ("teacher", "class", "room"):
        if any(kind == resource_type for kind, _origin in pairs):
            return unavailability_cause(resource_type)
    return OTHER


def unresolved_lesson_cause(
    *,
    owner_units: Iterable[int],
    total_pairs: int,
    owned_pairs: int,
) -> str:
    """Why no unit holds a published lesson any more (curriculum causes)."""
    owners = set(owner_units)
    if not owners:
        return SUBJECT_REMOVED
    if len(owners) > 1:
        return LESSONS_MERGED_OR_SPLIT
    if total_pairs > 0 and owned_pairs < total_pairs:
        return MODULE_RETIRED_OR_SHORTENED
    return LESSONS_MERGED_OR_SPLIT


def _effective_teacher(
    lesson: ScheduledLesson, teacher_by_assignment: Mapping[int, int]
) -> int | None:
    if lesson.teacher_id is not None:
        return lesson.teacher_id
    return teacher_by_assignment.get(lesson.assignment_id)


def _lesson_view(lesson: ScheduledLesson, teacher_id: int | None) -> dict[str, Any]:
    return {
        "date": lesson.period.school_date.isoformat(),
        "start": lesson.period.start_local.strftime("%H:%M"),
        "end": lesson.period.end_local.strftime("%H:%M"),
        "room_id": lesson.room_id,
        "teacher_id": teacher_id,
    }


def _same_position(first: ScheduledLesson, second: ScheduledLesson) -> bool:
    return (
        first.period.school_date == second.period.school_date
        and first.period.start_local == second.period.start_local
        and first.period.end_local == second.period.end_local
    )


def published_lesson_changes(
    published_lessons: Sequence[ScheduledLesson],
    proposed_lessons: Sequence[ScheduledLesson],
    *,
    published_until: date | None,
    now_utc: datetime,
    teacher_by_assignment: Mapping[int, int],
    reasons: Mapping[int, str] | None = None,
    class_ids_by_lesson: Mapping[int, tuple[int, ...]] | None = None,
    subject_by_lesson: Mapping[int, int | None] | None = None,
) -> list[dict[str, Any]]:
    """The published lessons visible today that changed, moved or left the proposal."""
    if published_until is None:
        return []
    proposed = {lesson.lesson_id: lesson for lesson in proposed_lessons}
    rows: list[dict[str, Any]] = []
    for lesson in sorted(
        (
            row
            for row in published_lessons
            if row.period.school_date <= published_until and row.period.start_utc > now_utc
        ),
        key=lambda row: (row.period.start_utc, row.lesson_id),
    ):
        after = proposed.get(lesson.lesson_id)
        before_teacher = _effective_teacher(lesson, teacher_by_assignment)
        after_teacher = None if after is None else _effective_teacher(after, teacher_by_assignment)
        if after is None:
            change_type = "REMOVED"
            code = reason_or_other(reasons, lesson.lesson_id)
        elif not _same_position(lesson, after):
            change_type = "MOVED"
            code = reason_or_other(reasons, lesson.lesson_id)
        elif lesson.room_id != after.room_id:
            change_type = "ROOM_CHANGED"
            code = reason_or_other(reasons, lesson.lesson_id)
        elif before_teacher != after_teacher:
            change_type = "TEACHER_CHANGED"
            code = reason_or_other(reasons, lesson.lesson_id)
            if code == OTHER:
                code = TEACHER_CHANGED
        else:
            continue
        classes = tuple(
            (class_ids_by_lesson or {}).get(lesson.lesson_id, tuple(lesson.class_ids or ()))
        )
        rows.append(
            {
                "lesson_id": lesson.lesson_id,
                "class_id": classes[0] if classes else None,
                "class_ids": list(classes),
                "subject_id": (subject_by_lesson or {}).get(lesson.lesson_id),
                "change_type": change_type,
                "reason_code": code,
                "reason_label": cause_label(code),
                "before": _lesson_view(lesson, before_teacher),
                "after": (None if after is None else _lesson_view(after, after_teacher)),
            }
        )
    return rows


def published_group_changes(
    published_groups: Sequence[GroupLesson],
    final_groups: Sequence[GroupLesson],
    *,
    published_until: date | None,
    now_utc: datetime,
    blocked_dates: frozenset[date],
    class_blocked_dates: Mapping[int, frozenset[date]] | None = None,
) -> list[dict[str, Any]]:
    """Published group lessons that stay marked on a closed day (F6-R58)."""
    if published_until is None:
        return []
    kept = {
        (group.group_id, group.period.start_utc, group.period.end_utc) for group in final_groups
    }
    class_blocks = class_blocked_dates or {}
    rows: list[dict[str, Any]] = []
    for group in sorted(published_groups, key=lambda row: (row.period.start_utc, row.group_id)):
        day = group.period.school_date
        if day > published_until or group.period.start_utc <= now_utc:
            continue
        if (group.group_id, group.period.start_utc, group.period.end_utc) not in kept:
            continue
        closed = day in blocked_dates or any(
            day in class_blocks.get(class_id, frozenset()) for class_id in group.class_ids
        )
        if not closed:
            continue
        classes = tuple(group.class_ids or ())
        view = {
            "date": day.isoformat(),
            "start": group.period.start_local.strftime("%H:%M"),
            "end": group.period.end_local.strftime("%H:%M"),
            "room_id": group.room_id,
            "teacher_id": group.teacher_id,
        }
        rows.append(
            {
                "lesson_id": None,
                "group_id": group.group_id,
                "group_name": None,
                "class_id": classes[0] if classes else None,
                "class_ids": list(classes),
                "subject_id": None,
                "change_type": GROUP_ON_CLOSED_DAY,
                "reason_code": GROUP_ON_CLOSED_DAY,
                "reason_label": cause_label(GROUP_ON_CLOSED_DAY),
                "before": view,
                "after": view,
            }
        )
    return rows


def build_published_changes(
    published_lessons: Sequence[ScheduledLesson],
    proposed_lessons: Sequence[ScheduledLesson],
    *,
    published_until: date | None,
    now_utc: datetime,
    teacher_by_assignment: Mapping[int, int],
    reasons: Mapping[int, str] | None = None,
    class_ids_by_lesson: Mapping[int, tuple[int, ...]] | None = None,
    subject_by_lesson: Mapping[int, int | None] | None = None,
    published_groups: Sequence[GroupLesson] = (),
    final_groups: Sequence[GroupLesson] = (),
    blocked_dates: frozenset[date] = frozenset(),
    class_blocked_dates: Mapping[int, frozenset[date]] | None = None,
) -> list[dict[str, Any]]:
    """Every published lesson (and closed-day group lesson) that the proposal changes."""
    rows = published_lesson_changes(
        published_lessons,
        proposed_lessons,
        published_until=published_until,
        now_utc=now_utc,
        teacher_by_assignment=teacher_by_assignment,
        reasons=reasons,
        class_ids_by_lesson=class_ids_by_lesson,
        subject_by_lesson=subject_by_lesson,
    )
    rows.extend(
        published_group_changes(
            published_groups,
            final_groups,
            published_until=published_until,
            now_utc=now_utc,
            blocked_dates=blocked_dates,
            class_blocked_dates=class_blocked_dates,
        )
    )
    rows.sort(
        key=lambda row: (
            row["before"]["date"],
            row["before"]["start"],
            row["lesson_id"] or 0,
            row.get("group_id") or 0,
        )
    )
    return rows
