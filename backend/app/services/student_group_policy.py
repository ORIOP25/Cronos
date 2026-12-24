"""Pure rules of student groups (S18). No framework or SQLAlchemy import."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping


def impossible_classes(
    group_teacher_id: int,
    teachers_of_class: Mapping[int, Collection[int]],
    joint_group_of_class: Mapping[int, int],
) -> dict[int, list[int]]:
    """Linked classes that need one teacher in two places at the same time, per teacher.

    ``teachers_of_class`` holds the teachers of each linked class in the linked
    subject. Classes in one joint lesson of that subject count as one (R21). The
    group teacher cannot teach any linked class (W24, R20).
    """
    classes_of: dict[int, list[int]] = defaultdict(list)
    for class_id, teachers in teachers_of_class.items():
        for teacher_id in teachers:
            classes_of[teacher_id].append(class_id)
    impossible = {}
    for teacher_id, class_ids in classes_of.items():
        lessons = {
            ("joint", joint_group_of_class[class_id])
            if class_id in joint_group_of_class
            else ("class", class_id)
            for class_id in class_ids
        }
        if teacher_id == group_teacher_id or len(lessons) > 1:
            impossible[teacher_id] = sorted(class_ids)
    return impossible


def group_input(group) -> dict:
    """What a group asks of the engine: no name and no author, so a rename changes nothing."""
    return {
        "id": group.id,
        "teacher_id": group.teacher_id,
        "room_id": group.room_id,
        "subject_id": group.subject_id,
        "weekly_minutes": group.weekly_minutes,
        "lessons_per_day": group.lessons_per_day,
        "starts_on": group.starts_on,
        "ends_on": group.ends_on,
        "classes": [
            {"class_id": row.class_id, "student_count": row.student_count, "linked": row.linked}
            for row in sorted(group.classes, key=lambda row: row.class_id)
        ],
    }
