"""Pure eSchooling preparation: one row per class-hour, missing codes and exact diff.

No database, no HTTP layer and no clock live here (Phase 6, W18-W21). The
service reads the school's codes and the weekly schedule, and passes plain
values to these functions.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, time
from typing import Any

HOUR_MINUTES = 60
FILE_NOTICE = "O ficheiro fica disponível quando a escola entregar o modelo oficial."

CHANGE_SWAPPED = "SWAPPED"
CHANGE_ROOM_CHANGED = "ROOM_CHANGED"
CHANGE_MOVED = "MOVED"
CHANGE_CREATED = "CREATED"
CHANGE_REMOVED = "REMOVED"

CHANGE_LABELS = {
    CHANGE_SWAPPED: "trocada",
    CHANGE_ROOM_CHANGED: "mudou de sala",
    CHANGE_MOVED: "movida",
    CHANGE_CREATED: "criada",
    CHANGE_REMOVED: "removida",
}

SNAPSHOT_KEYS = (
    "class_id",
    "subject_id",
    "teacher_id",
    "room_id",
    "school_date",
    "start_time",
    "duration_minutes",
    "cancelled",
)

PRESENTATION_KEYS = (
    "class_code",
    "class_name",
    "grade_level",
    "subject_code",
    "subject_name",
    "teacher_process_number",
    "teacher_name",
    "room_code",
    "room_name",
)

ENTITY_ORDER = {"room": 0, "class": 1, "subject": 2, "teacher": 3}


@dataclass(frozen=True)
class EschoolingDirectory:
    """Codes and names read once from the school's records."""

    classes: Mapping[int, Mapping[str, Any]] = field(default_factory=dict)
    rooms: Mapping[int, Mapping[str, Any]] = field(default_factory=dict)
    subjects: Mapping[int, Mapping[str, Any]] = field(default_factory=dict)
    teachers: Mapping[int, Mapping[str, Any]] = field(default_factory=dict)
    class_subjects: Mapping[tuple[int, int], str | None] = field(default_factory=dict)


@dataclass(frozen=True)
class EschoolingBuild:
    ready_rows: tuple[dict[str, Any], ...]
    all_rows: tuple[dict[str, Any], ...]
    manual_items: tuple[dict[str, Any], ...]
    missing_codes: tuple[dict[str, Any], ...]
    missing_code_lessons: int


def _clean_code(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _parse_date(value: Any) -> date:
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def _parse_time(value: Any) -> time:
    if isinstance(value, time):
        return value
    return time.fromisoformat(str(value))


def _clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _split_lesson(start: time, end: time) -> list[tuple[str, int]]:
    start_minutes = start.hour * 60 + start.minute
    end_minutes = end.hour * 60 + end.minute
    duration = end_minutes - start_minutes
    if duration <= 0:
        return []
    slices: list[tuple[str, int]] = []
    offset = 0
    while duration - offset > HOUR_MINUTES:
        slices.append((_clock(start_minutes + offset), HOUR_MINUTES))
        offset += HOUR_MINUTES
    slices.append((_clock(start_minutes + offset), duration - offset))
    return slices


def _slot_cancelled(slot: Mapping[str, Any]) -> bool:
    return slot.get("occurrence_status") == "GAP" and slot.get("lesson_log_status") == "OCCURRENCE"


def _class_code(directory: EschoolingDirectory, class_id: int) -> str | None:
    return _clean_code((directory.classes.get(class_id) or {}).get("external_code"))


def _subject_code(directory: EschoolingDirectory, class_id: int, subject_id: int) -> str | None:
    own = _clean_code(directory.class_subjects.get((class_id, subject_id)))
    if own is not None:
        return own
    return _clean_code((directory.subjects.get(subject_id) or {}).get("external_code"))


def _teacher_code(directory: EschoolingDirectory, teacher_id: int) -> str | None:
    return _clean_code((directory.teachers.get(teacher_id) or {}).get("process_number"))


def _room_code(directory: EschoolingDirectory, room_id: int | None) -> str | None:
    if room_id is None:
        return None
    return _clean_code((directory.rooms.get(room_id) or {}).get("external_code"))


def _sort_value(value: Any) -> int:
    return int(value) if value is not None else 0


def row_sort_key(row: Mapping[str, Any]) -> tuple:
    return (
        str(row.get("school_date") or ""),
        str(row.get("start_time") or ""),
        _sort_value(row.get("class_id")),
        _sort_value(row.get("subject_id")),
        _sort_value(row.get("teacher_id")),
        _sort_value(row.get("room_id")),
        bool(row.get("cancelled", False)),
    )


def _presentation(
    row: Mapping[str, Any],
    directory: EschoolingDirectory,
    *,
    fallback_names: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    names = fallback_names or {}
    class_id = int(row["class_id"])
    subject_id = int(row["subject_id"])
    teacher_id = int(row["teacher_id"])
    room_id = row.get("room_id")
    class_meta = directory.classes.get(class_id) or {}
    subject_meta = directory.subjects.get(subject_id) or {}
    teacher_meta = directory.teachers.get(teacher_id) or {}
    room_meta = directory.rooms.get(int(room_id)) or {} if room_id is not None else {}
    return {
        "class_code": _class_code(directory, class_id),
        "class_name": str(class_meta.get("name") or names.get("class_name") or ""),
        "grade_level": class_meta.get("grade_level"),
        "subject_code": _subject_code(directory, class_id, subject_id),
        "subject_name": str(subject_meta.get("name") or names.get("subject_name") or ""),
        "teacher_process_number": _teacher_code(directory, teacher_id),
        "teacher_name": str(teacher_meta.get("name") or names.get("teacher_name") or ""),
        "room_code": _room_code(directory, room_id),
        "room_name": str(room_meta.get("name") or names.get("room_name") or ""),
    }


def present_row(row: Mapping[str, Any], directory: EschoolingDirectory) -> dict[str, Any]:
    """A stored identifier row with current names and codes for display."""
    class_id = int(row["class_id"])
    subject_id = int(row["subject_id"])
    teacher_id = int(row["teacher_id"])
    room_id = row.get("room_id")
    presented = _presentation(
        row,
        directory,
        fallback_names={
            "class_name": row.get("class_name", ""),
            "subject_name": row.get("subject_name", ""),
            "teacher_name": row.get("teacher_name", ""),
            "room_name": row.get("room_name", ""),
        },
    )
    return {
        "class_id": class_id,
        "subject_id": subject_id,
        "teacher_id": teacher_id,
        "room_id": int(room_id) if room_id is not None else None,
        "school_date": _parse_date(row["school_date"]).isoformat(),
        "start_time": str(row["start_time"])[:5],
        "duration_minutes": int(row.get("duration_minutes") or HOUR_MINUTES),
        "cancelled": bool(row.get("cancelled", False)),
        **presented,
    }


def _manual_item(
    slot: Mapping[str, Any],
    *,
    reason: str,
    label_pt: str,
    classes: Sequence[Mapping[str, Any]],
    subject: Mapping[str, Any] | None,
) -> dict[str, Any]:
    timeslot = slot.get("timeslot") or {}
    teacher = slot.get("teacher") or {}
    room = slot.get("room") or None
    return {
        "reason": reason,
        "label_pt": label_pt,
        "school_date": _parse_date(slot["date"]).isoformat(),
        "start_time": str(timeslot.get("start_time") or "")[:5],
        "end_time": str(timeslot.get("end_time") or "")[:5],
        "class_ids": [int(item["id"]) for item in classes if item.get("id") is not None],
        "class_names": [str(item.get("name") or "") for item in classes],
        "subject_id": int(subject["id"]) if subject and subject.get("id") is not None else None,
        "subject_name": str(subject.get("name") or "") if subject else None,
        "teacher_id": (int(teacher["id"]) if teacher and teacher.get("id") is not None else None),
        "teacher_name": str(teacher.get("name") or "") if teacher else None,
        "room_id": int(room["id"]) if room and room.get("id") is not None else None,
        "room_name": str(room.get("name") or "") if room else None,
    }


def build_eschooling(
    slots: Sequence[Mapping[str, Any]],
    directory: EschoolingDirectory,
) -> EschoolingBuild:
    """Turn weekly schedule slots into eSchooling hour rows, manual items and code errors."""
    all_rows: list[dict[str, Any]] = []
    manual_items: list[dict[str, Any]] = []

    for slot in slots:
        block_source = slot.get("block_source")
        subject = slot.get("subject") or None
        has_subject = bool(subject and subject.get("id") is not None)
        class_info = slot.get("class_info") or None
        class_infos = list(slot.get("class_infos") or [])

        if block_source == "group":
            if len(class_infos) > 1 or not has_subject:
                if not class_infos and class_info is not None:
                    class_infos = [class_info]
                manual_items.append(
                    _manual_item(
                        slot,
                        reason="group" if len(class_infos) > 1 else "no_subject",
                        label_pt=(
                            "Aula de grupo com várias turmas"
                            if len(class_infos) > 1
                            else "Atividade sem disciplina"
                        ),
                        classes=class_infos,
                        subject=subject,
                    )
                )
                continue
            target_classes = class_infos or ([class_info] if class_info else [])
        else:
            if not has_subject:
                classes = [class_info] if class_info else class_infos
                manual_items.append(
                    _manual_item(
                        slot,
                        reason="no_subject",
                        label_pt="Atividade sem disciplina",
                        classes=classes,
                        subject=subject,
                    )
                )
                continue
            if class_info is not None:
                target_classes = [class_info]
            else:
                target_classes = class_infos

        if not has_subject or not target_classes:
            continue

        timeslot = slot.get("timeslot") or {}
        start = _parse_time(timeslot.get("start_time"))
        end = _parse_time(timeslot.get("end_time"))
        slices = _split_lesson(start, end)
        if not slices:
            continue

        school_date = _parse_date(slot["date"]).isoformat()
        cancelled = _slot_cancelled(slot)
        teacher = slot.get("teacher") or {}
        teacher_id = int(teacher["id"])
        room = slot.get("room") or None
        room_id = int(room["id"]) if room and room.get("id") is not None else None
        subject_id = int(subject["id"])
        subject_name = str(subject.get("name") or "")
        teacher_name = str(teacher.get("name") or "")
        room_name = str(room.get("name") or "") if room else ""

        for class_member in target_classes:
            class_id = int(class_member["id"])
            class_name = str(class_member.get("name") or "")
            base_row = {
                "class_id": class_id,
                "subject_id": subject_id,
                "teacher_id": teacher_id,
                "room_id": room_id,
                "school_date": school_date,
                "cancelled": cancelled,
            }
            presentation = _presentation(
                base_row,
                directory,
                fallback_names={
                    "class_name": class_name,
                    "subject_name": subject_name,
                    "teacher_name": teacher_name,
                    "room_name": room_name,
                },
            )
            for start_time, minutes in slices:
                all_rows.append(
                    {
                        **base_row,
                        "start_time": start_time,
                        "duration_minutes": minutes,
                        **presentation,
                    }
                )

    all_rows.sort(key=row_sort_key)
    manual_items.sort(
        key=lambda item: (
            item["school_date"],
            item["start_time"],
            tuple(item["class_names"]),
            item["teacher_name"] or "",
        )
    )

    missing_affected: dict[tuple[str, int | None, str], int] = defaultdict(int)
    affected_rows = 0
    for row in all_rows:
        missing: list[tuple[str, int | None, str]] = []
        if row["class_code"] is None:
            missing.append(("class", row["class_id"], row["class_name"] or "Turma"))
        if row["subject_code"] is None:
            missing.append(("subject", row["subject_id"], row["subject_name"] or "Disciplina"))
        if row["teacher_process_number"] is None:
            missing.append(("teacher", row["teacher_id"], row["teacher_name"] or "Professor"))
        if row["room_code"] is None:
            missing.append(
                (
                    "room",
                    row["room_id"],
                    row["room_name"] or ("Sem sala" if row["room_id"] is None else "Sala"),
                )
            )
        if missing:
            affected_rows += 1
            for key in missing:
                missing_affected[key] += 1

    missing_codes = tuple(
        {
            "entity_type": entity_type,
            "entity_id": entity_id,
            "name": name,
            "affected_lessons": count,
            "current_code": None,
            "course_id": (
                (directory.classes.get(entity_id) or {}).get("course_id")
                if entity_type == "class" and entity_id is not None
                else None
            ),
            "member_id": (
                (directory.teachers.get(entity_id) or {}).get("member_id")
                if entity_type == "teacher" and entity_id is not None
                else None
            ),
        }
        for (entity_type, entity_id, name), count in sorted(
            missing_affected.items(),
            key=lambda item: (
                ENTITY_ORDER.get(item[0][0], 99),
                _sort_value(item[0][1]),
                item[0][2],
            ),
        )
    )
    ready_rows = tuple(row for row in all_rows if _row_has_all_codes(row))
    return EschoolingBuild(
        ready_rows=ready_rows,
        all_rows=tuple(all_rows),
        manual_items=tuple(manual_items),
        missing_codes=missing_codes,
        missing_code_lessons=affected_rows,
    )


def _row_has_all_codes(row: Mapping[str, Any]) -> bool:
    return all(
        row.get(key) is not None
        for key in ("class_code", "subject_code", "teacher_process_number", "room_code")
    )


def _normalise(row: Mapping[str, Any]) -> dict[str, Any]:
    room_id = row.get("room_id")
    duration = row.get("duration_minutes")
    return {
        "class_id": int(row["class_id"]),
        "subject_id": int(row["subject_id"]),
        "teacher_id": int(row["teacher_id"]),
        "room_id": int(room_id) if room_id is not None else None,
        "school_date": _parse_date(row["school_date"]).isoformat(),
        "start_time": str(row["start_time"])[:5],
        "duration_minutes": int(duration) if duration is not None else 60,
        "cancelled": bool(row.get("cancelled", False)),
    }


def _full_key(norm: Mapping[str, Any]) -> tuple:
    return (
        norm["class_id"],
        norm["subject_id"],
        norm["teacher_id"],
        norm["room_id"],
        norm["school_date"],
        norm["start_time"],
        norm["duration_minutes"],
        norm["cancelled"],
    )


def _sort_key_norm(norm: Mapping[str, Any]) -> tuple:
    return (
        norm["school_date"],
        norm["start_time"],
        norm["class_id"],
        norm["subject_id"],
        norm["teacher_id"],
        _sort_value(norm["room_id"]),
        norm["cancelled"],
    )


def _change(
    change_type: str,
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any] | None,
) -> dict[str, Any]:
    return {
        "change_type": change_type,
        "label_pt": CHANGE_LABELS[change_type],
        "before": dict(before) if before is not None else None,
        "after": dict(after) if after is not None else None,
    }


def diff_eschooling_snapshots(
    passed: Sequence[Mapping[str, Any]],
    current: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Exact, ordered comparison of two eSchooling snapshots (W18)."""
    passed_items = sorted(
        ((dict(row), _normalise(row)) for row in passed),
        key=lambda item: _sort_key_norm(item[1]),
    )
    current_items = sorted(
        ((dict(row), _normalise(row)) for row in current),
        key=lambda item: _sort_key_norm(item[1]),
    )
    used_passed = [False] * len(passed_items)
    used_current = [False] * len(current_items)
    changes: list[dict[str, Any]] = []

    exact_buckets: dict[tuple, list[int]] = defaultdict(list)
    for index, (_row, norm) in enumerate(current_items):
        exact_buckets[_full_key(norm)].append(index)
    for passed_index, (_row, norm) in enumerate(passed_items):
        bucket = exact_buckets.get(_full_key(norm))
        if bucket:
            current_index = bucket.pop(0)
            used_passed[passed_index] = True
            used_current[current_index] = True

    # 2. Same class, time, subject, teacher and cancelled state, other room -> ROOM_CHANGED.
    # Running this before SWAPPED prevents cross-pairing parallel rows in the same slot.
    room_buckets: dict[tuple, list[int]] = defaultdict(list)
    for index, (_row, norm) in enumerate(current_items):
        if not used_current[index]:
            room_buckets[
                (
                    norm["class_id"],
                    norm["school_date"],
                    norm["start_time"],
                    norm["subject_id"],
                    norm["teacher_id"],
                    norm["duration_minutes"],
                    norm["cancelled"],
                )
            ].append(index)
    for passed_index, (passed_row, norm) in enumerate(passed_items):
        if used_passed[passed_index]:
            continue
        bucket = room_buckets.get(
            (
                norm["class_id"],
                norm["school_date"],
                norm["start_time"],
                norm["subject_id"],
                norm["teacher_id"],
                norm["duration_minutes"],
                norm["cancelled"],
            ),
            [],
        )
        room_index = next(
            (
                index
                for index in bucket
                if not used_current[index] and current_items[index][1]["room_id"] != norm["room_id"]
            ),
            None,
        )
        if room_index is not None:
            used_passed[passed_index] = True
            used_current[room_index] = True
            changes.append(_change(CHANGE_ROOM_CHANGED, passed_row, current_items[room_index][0]))

    # 3. Same class and time, other subject/teacher/duration/cancelled state -> SWAPPED.
    slot_buckets: dict[tuple, list[int]] = defaultdict(list)
    for index, (_row, norm) in enumerate(current_items):
        if not used_current[index]:
            slot_buckets[(norm["class_id"], norm["school_date"], norm["start_time"])].append(index)
    for passed_index, (passed_row, norm) in enumerate(passed_items):
        if used_passed[passed_index]:
            continue
        bucket = slot_buckets.get((norm["class_id"], norm["school_date"], norm["start_time"]), [])
        swapped_index = next(
            (
                index
                for index in bucket
                if not used_current[index]
                and (
                    current_items[index][1]["subject_id"] != norm["subject_id"]
                    or current_items[index][1]["teacher_id"] != norm["teacher_id"]
                    or current_items[index][1]["duration_minutes"] != norm["duration_minutes"]
                    or current_items[index][1]["cancelled"] != norm["cancelled"]
                )
            ),
            None,
        )
        if swapped_index is not None:
            used_passed[passed_index] = True
            used_current[swapped_index] = True
            changes.append(_change(CHANGE_SWAPPED, passed_row, current_items[swapped_index][0]))

    # 4. Same class, subject and cancelled state at another time -> MOVED.
    move_buckets: dict[tuple, list[int]] = defaultdict(list)
    for index, (_row, norm) in enumerate(current_items):
        if not used_current[index]:
            move_buckets[(norm["class_id"], norm["subject_id"], norm["cancelled"])].append(index)
    for passed_index, (passed_row, norm) in enumerate(passed_items):
        if used_passed[passed_index]:
            continue
        bucket = move_buckets.get((norm["class_id"], norm["subject_id"], norm["cancelled"]), [])
        moved_index = next(
            (
                index
                for index in bucket
                if not used_current[index]
                and (
                    current_items[index][1]["school_date"] != norm["school_date"]
                    or current_items[index][1]["start_time"] != norm["start_time"]
                )
            ),
            None,
        )
        if moved_index is not None:
            used_passed[passed_index] = True
            used_current[moved_index] = True
            changes.append(_change(CHANGE_MOVED, passed_row, current_items[moved_index][0]))

    # 5. Remaining current rows -> CREATED.
    for index, (current_row, _norm) in enumerate(current_items):
        if not used_current[index]:
            used_current[index] = True
            changes.append(_change(CHANGE_CREATED, None, current_row))

    # 6. Remaining passed rows -> REMOVED.
    for index, (passed_row, _norm) in enumerate(passed_items):
        if not used_passed[index]:
            used_passed[index] = True
            changes.append(_change(CHANGE_REMOVED, passed_row, None))

    def change_sort_key(change: Mapping[str, Any]) -> tuple:
        anchor = change["after"] or change["before"]
        return (*row_sort_key(anchor), change["change_type"])

    changes.sort(key=change_sort_key)
    return changes


def compact_row(row: Mapping[str, Any]) -> dict[str, Any]:
    normalised = _normalise(row)
    return {
        "class_id": normalised["class_id"],
        "subject_id": normalised["subject_id"],
        "teacher_id": normalised["teacher_id"],
        "room_id": normalised["room_id"],
        "school_date": normalised["school_date"],
        "start_time": normalised["start_time"],
        "duration_minutes": int(row.get("duration_minutes") or HOUR_MINUTES),
        "cancelled": normalised["cancelled"],
    }


def snapshot_payload(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    ordered = sorted((compact_row(row) for row in rows), key=row_sort_key)
    return {"rows": ordered}


def snapshot_bytes(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def snapshot_sha256(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(snapshot_bytes(payload)).hexdigest()
