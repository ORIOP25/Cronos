"""Pure eSchooling rows, missing codes and snapshot comparison (Phase 6, W18-W21)."""

from __future__ import annotations

from datetime import date

from app.exports import eschooling


def _directory(**overrides):
    values = {
        "classes": {
            1: {"name": "A", "grade_level": 10, "external_code": "CA"},
            2: {"name": "B", "grade_level": 10, "external_code": "CB"},
        },
        "rooms": {20: {"name": "Sala", "external_code": "RS"}},
        "subjects": {1: {"name": "Mat", "external_code": "SM"}},
        "teachers": {10: {"name": "Prof", "process_number": "P10"}},
        "class_subjects": {},
    }
    values.update(overrides)
    return eschooling.EschoolingDirectory(**values)


def _slot(
    *,
    class_id: int = 1,
    class_name: str = "A",
    subject_id: int | None = 1,
    subject_name: str = "Mat",
    teacher_id: int = 10,
    teacher_name: str = "Prof",
    room_id: int | None = 20,
    room_name: str = "Sala",
    school_date: date = date(2026, 9, 21),
    start_time: str = "09:00",
    end_time: str = "10:00",
    block_source: str = "planned",
    occurrence_status: str | None = None,
    lesson_log_status: str | None = None,
    class_infos: list[dict] | None = None,
) -> dict:
    subject = None if subject_id is None else {"id": subject_id, "name": subject_name}
    return {
        "block_source": block_source,
        "date": school_date.isoformat(),
        "timeslot": {"start_time": start_time, "end_time": end_time},
        "subject": subject,
        "teacher": {"id": teacher_id, "name": teacher_name},
        "room": None if room_id is None else {"id": room_id, "name": room_name},
        "class_info": None if class_infos is not None else {"id": class_id, "name": class_name},
        "class_infos": class_infos or [],
        "occurrence_status": occurrence_status,
        "lesson_log_status": lesson_log_status,
    }


def _row(
    *,
    class_id: int = 1,
    subject_id: int = 1,
    teacher_id: int = 10,
    room_id: int = 20,
    school_date: str = "2026-09-21",
    start_time: str = "09:00",
    duration_minutes: int = 60,
    cancelled: bool = False,
) -> dict:
    return {
        "class_id": class_id,
        "subject_id": subject_id,
        "teacher_id": teacher_id,
        "room_id": room_id,
        "school_date": school_date,
        "start_time": start_time,
        "duration_minutes": duration_minutes,
        "cancelled": cancelled,
    }


def test_build_splits_two_hour_lesson_and_joint_per_class():
    slots = [
        _slot(start_time="09:00", end_time="11:00"),
        _slot(class_id=1, class_name="A", start_time="14:00", end_time="15:00"),
        _slot(class_id=2, class_name="B", start_time="14:00", end_time="15:00"),
    ]

    build = eschooling.build_eschooling(slots, _directory())

    assert build.missing_code_lessons == 0
    assert len(build.ready_rows) == 4
    two_hour = [row for row in build.ready_rows if row["start_time"] in {"09:00", "10:00"}]
    assert [(row["start_time"], row["duration_minutes"]) for row in two_hour] == [
        ("09:00", 60),
        ("10:00", 60),
    ]
    joint = [row for row in build.ready_rows if row["start_time"] == "14:00"]
    assert {(row["class_id"], row["class_code"]) for row in joint} == {
        (1, "CA"),
        (2, "CB"),
    }


def test_build_no_row_with_missing_code_groups_by_entity():
    slots = [
        _slot(start_time=f"{hour:02d}:00", end_time=f"{hour + 1:02d}:00") for hour in (9, 10, 11)
    ]
    directory = _directory(rooms={20: {"name": "Sala", "external_code": None}})

    build = eschooling.build_eschooling(slots, directory)

    assert build.ready_rows == ()
    assert len(build.all_rows) == 3
    assert build.missing_code_lessons == 3
    assert build.missing_codes == (
        {
            "entity_type": "room",
            "entity_id": 20,
            "name": "Sala",
            "affected_lessons": 3,
            "current_code": None,
            "course_id": None,
            "member_id": None,
        },
    )


def test_build_group_and_no_subject_go_to_manual_items():
    slots = [
        _slot(
            block_source="group",
            subject_id=None,
            class_infos=[{"id": 1, "name": "A"}, {"id": 2, "name": "B"}],
        ),
        _slot(subject_id=None, start_time="10:00", end_time="11:00"),
    ]

    build = eschooling.build_eschooling(slots, _directory())

    assert build.ready_rows == ()
    assert build.all_rows == ()
    assert [(item["reason"], item["label_pt"]) for item in build.manual_items] == [
        ("group", "Aula de grupo com várias turmas"),
        ("no_subject", "Atividade sem disciplina"),
    ]
    assert build.manual_items[0]["class_ids"] == [1, 2]
    assert build.manual_items[1]["class_ids"] == [1]


def test_subject_code_override_per_class():
    slots = [
        _slot(class_id=1, subject_id=1),
        _slot(class_id=2, class_name="B", subject_id=1),
    ]
    directory = _directory(
        subjects={1: {"name": "Mat", "external_code": "SUB"}},
        class_subjects={(1, 1): "OWN", (2, 1): None},
    )

    build = eschooling.build_eschooling(slots, directory)

    codes = {row["class_id"]: row["subject_code"] for row in build.ready_rows}
    assert codes == {1: "OWN", 2: "SUB"}


def test_cancelled_gap_and_pending_absence():
    slots = [
        _slot(
            start_time="09:00",
            end_time="10:00",
            occurrence_status="GAP",
            lesson_log_status="OCCURRENCE",
        ),
        _slot(
            start_time="10:00",
            end_time="11:00",
            occurrence_status="PENDING",
            lesson_log_status="OCCURRENCE",
        ),
    ]

    build = eschooling.build_eschooling(slots, _directory())

    by_start = {row["start_time"]: row for row in build.ready_rows}
    assert by_start["09:00"]["cancelled"] is True
    assert by_start["10:00"]["cancelled"] is False


def test_diff_all_change_types_and_priority():
    exact = _row()
    assert eschooling.diff_eschooling_snapshots([exact], [exact]) == []

    swapped_subject = eschooling.diff_eschooling_snapshots(
        [_row(subject_id=1, room_id=20)],
        [_row(subject_id=2, room_id=21)],
    )
    assert [(change["change_type"], change["label_pt"]) for change in swapped_subject] == [
        ("SWAPPED", "trocada")
    ]

    swapped_teacher = eschooling.diff_eschooling_snapshots(
        [_row(teacher_id=10)],
        [_row(teacher_id=11)],
    )
    assert [change["change_type"] for change in swapped_teacher] == ["SWAPPED"]

    swapped_cancelled = eschooling.diff_eschooling_snapshots(
        [_row(cancelled=False)],
        [_row(cancelled=True)],
    )
    assert [change["change_type"] for change in swapped_cancelled] == ["SWAPPED"]

    room_changed = eschooling.diff_eschooling_snapshots(
        [_row(room_id=20)],
        [_row(room_id=21)],
    )
    assert [(change["change_type"], change["label_pt"]) for change in room_changed] == [
        ("ROOM_CHANGED", "mudou de sala")
    ]
    assert room_changed[0]["before"]["room_id"] == 20
    assert room_changed[0]["after"]["room_id"] == 21

    moved = eschooling.diff_eschooling_snapshots(
        [_row(room_id=20, teacher_id=10)],
        [_row(room_id=21, teacher_id=11, school_date="2026-09-22", start_time="11:00")],
    )
    assert [(change["change_type"], change["label_pt"]) for change in moved] == [
        ("MOVED", "movida")
    ]

    combined = eschooling.diff_eschooling_snapshots(
        [
            _row(subject_id=1, school_date="2026-09-21", start_time="09:00"),
            _row(subject_id=2, school_date="2026-09-21", start_time="10:00"),
            _row(subject_id=3, school_date="2026-09-21", start_time="11:00"),
            _row(subject_id=4, school_date="2026-09-21", start_time="12:00"),
            _row(subject_id=5, school_date="2026-09-21", start_time="13:00"),
        ],
        [
            _row(subject_id=1, school_date="2026-09-21", start_time="14:00"),
            _row(subject_id=2, school_date="2026-09-21", start_time="10:00", room_id=21),
            _row(subject_id=3, school_date="2026-09-21", start_time="11:00", teacher_id=11),
            _row(subject_id=6, school_date="2026-09-21", start_time="15:00"),
            _row(subject_id=5, school_date="2026-09-21", start_time="13:00"),
        ],
    )
    assert [change["change_type"] for change in combined] == [
        "ROOM_CHANGED",
        "SWAPPED",
        "REMOVED",
        "MOVED",
        "CREATED",
    ]
    assert [change["label_pt"] for change in combined] == [
        "mudou de sala",
        "trocada",
        "removida",
        "movida",
        "criada",
    ]
    assert combined[2]["after"] is None
    assert combined[4]["before"] is None


def test_diff_move_and_undo_zero_changes():
    passed = [_row(school_date="2026-09-21", start_time="09:00")]
    moved = [_row(school_date="2026-09-22", start_time="10:00")]

    assert [
        change["change_type"] for change in eschooling.diff_eschooling_snapshots(passed, moved)
    ] == ["MOVED"]
    assert eschooling.diff_eschooling_snapshots(passed, passed) == []


def test_diff_gap_after_pass_is_change_pending_is_not():
    passed = [_row(cancelled=False)]
    pending = [_row(cancelled=False)]
    gap = [_row(cancelled=True)]

    assert eschooling.diff_eschooling_snapshots(passed, pending) == []
    changes = eschooling.diff_eschooling_snapshots(passed, gap)
    assert [change["change_type"] for change in changes] == ["SWAPPED"]
    assert changes[0]["before"]["cancelled"] is False
    assert changes[0]["after"]["cancelled"] is True


def test_snapshot_payload_compact_and_sha_deterministic():
    first = {
        **_row(),
        "class_name": "A",
        "subject_name": "Mat",
        "teacher_name": "Prof",
        "room_name": "Sala",
    }
    second = {**_row(), "class_name": "Outro nome", "subject_name": "Outra"}
    reordered = [second, first]

    payload_one = eschooling.snapshot_payload([first])
    payload_two = eschooling.snapshot_payload([second])
    payload_reordered = eschooling.snapshot_payload(reordered)

    compact_keys = {
        "class_id",
        "subject_id",
        "teacher_id",
        "room_id",
        "school_date",
        "start_time",
        "duration_minutes",
        "cancelled",
    }
    assert set(payload_one["rows"][0]) == compact_keys
    assert payload_one == payload_two
    assert eschooling.snapshot_bytes(payload_one) == eschooling.snapshot_bytes(payload_two)
    assert eschooling.snapshot_sha256(payload_one) == eschooling.snapshot_sha256(payload_two)
    assert len(payload_reordered["rows"]) == 2


def test_diff_detects_duration_change_and_avoids_cross_pairing_room_changes():
    # Duration change (50 -> 60 min) must be reported instead of disappearing.
    dur_changes = eschooling.diff_eschooling_snapshots(
        [_row(duration_minutes=50)],
        [_row(duration_minutes=60)],
    )
    assert [change["change_type"] for change in dur_changes] == ["SWAPPED"]

    # Two parallel rows in the same slot that both moved room must both be ROOM_CHANGED.
    passed = [
        _row(subject_id=1, teacher_id=10, room_id=20),
        _row(subject_id=2, teacher_id=11, room_id=20),
    ]
    current = [
        _row(subject_id=1, teacher_id=10, room_id=21),
        _row(subject_id=2, teacher_id=11, room_id=21),
    ]
    room_changes = eschooling.diff_eschooling_snapshots(passed, current)
    assert [change["change_type"] for change in room_changes] == ["ROOM_CHANGED", "ROOM_CHANGED"]
