from app.scheduler.domain.public_timetable import public_week_slots

PUBLIC_KEYS = {
    "date",
    "day_of_week",
    "start_time",
    "end_time",
    "subject_id",
    "subject_name",
    "room_name",
    "status",
}


def _slot(*, start: str, subject: str, source: str = "planned", occurrence=None, room="Sala 1"):
    return {
        "block_source": source,
        "date": "2026-11-04",
        "timeslot": {"id": 7, "day_of_week": 2, "start_time": start, "end_time": "10:00"},
        "subject": {"id": len(subject), "name": subject},
        "teacher": {"id": 99, "name": "Ana Professora"},
        "room": None if room is None else {"id": 3, "name": room},
        "module": {"id": 4, "name": "UFCD 1", "hours_total": 25.0},
        "occurrence_status": occurrence,
        "lesson_log_summary": "Sumário privado",
        "lesson_log_notes": "Nota privada",
        "rejection_reason": "Motivo privado",
        "class_infos": [{"id": 1, "name": "10A"}],
    }


def test_public_slots_carry_only_subject_room_and_time():
    [slot] = public_week_slots([_slot(start="09:00", subject="Português")])

    assert slot == {
        "date": "2026-11-04",
        "day_of_week": 2,
        "start_time": "09:00",
        "end_time": "10:00",
        "subject_id": len("Português"),
        "subject_name": "Português",
        "room_name": "Sala 1",
        "status": "SCHEDULED",
    }
    assert set(slot) == PUBLIC_KEYS
    assert "Ana Professora" not in repr(slot)


def test_lesson_state_follows_the_direction_decision():
    slots = public_week_slots(
        [
            _slot(start="08:00", subject="Matemática", occurrence="GAP"),
            _slot(start="09:00", subject="Inglês", occurrence="PENDING"),
            _slot(
                start="10:00",
                subject="Física",
                source="operational",
                occurrence="SUBSTITUTED",
                room=None,
            ),
            _slot(start="11:00", subject="Química", occurrence="SUBSTITUTED"),
            _slot(start="12:00", subject="História", occurrence="GIVEN"),
            _slot(start="13:00", subject="Filosofia", occurrence="REVOKED"),
        ]
    )

    assert [(slot["subject_name"], slot["status"]) for slot in slots] == [
        ("Matemática", "CANCELLED"),
        ("Inglês", "SCHEDULED"),
        ("Física", "SCHEDULED"),
        ("Química", "CANCELLED"),
        ("História", "SCHEDULED"),
        ("Filosofia", "SCHEDULED"),
    ]
    assert slots[2]["room_name"] is None
