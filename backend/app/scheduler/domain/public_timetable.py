"""Public class timetable: what a login-free visitor may see of a week.

Builds new dictionaries from the weekly view instead of filtering it, so a
field added to the weekly view never reaches the public link by accident.
Only the subject, the room and the time leave; nothing about teachers or groups.
"""

# A planned lesson with one of these decisions does not happen. When a
# substitute block is active, the weekly view already hides the original.
CANCELLING_DECISIONS = frozenset({"GAP", "SUBSTITUTED"})
GROUP_LESSON_LABEL = "Aula de grupo"


def _status(slot: dict) -> str:
    if slot["block_source"] != "operational" and slot["occurrence_status"] in CANCELLING_DECISIONS:
        return "CANCELLED"
    return "SCHEDULED"


def _public_slot(slot: dict) -> dict:
    subject = slot["subject"]
    # Only a group lesson has no subject; it says so and names nothing else.
    group = {} if subject else {"group_lesson": True}
    return {
        **group,
        "date": slot["date"],
        "day_of_week": slot["timeslot"]["day_of_week"],
        "start_time": slot["timeslot"]["start_time"],
        "end_time": slot["timeslot"]["end_time"],
        "subject_id": subject["id"] if subject else None,
        "subject_name": subject["name"] if subject else GROUP_LESSON_LABEL,
        "room_name": slot["room"]["name"] if slot["room"] else None,
        "status": _status(slot),
    }


def public_week_slots(slots: list[dict]) -> list[dict]:
    return [_public_slot(slot) for slot in slots]
