"""Public class timetable: what a login-free visitor may see of a week.

Builds new dictionaries from the weekly view instead of filtering it, so a
field added to the weekly view never reaches the public link by accident.
Only the subject, the room and the time leave; nothing about teachers.
"""

# A planned lesson with one of these decisions does not happen. When a
# substitute block is active, the weekly view already hides the original.
CANCELLING_DECISIONS = frozenset({"GAP", "SUBSTITUTED"})


def _status(slot: dict) -> str:
    if slot["block_source"] != "operational" and slot["occurrence_status"] in CANCELLING_DECISIONS:
        return "CANCELLED"
    return "SCHEDULED"


def public_week_slots(slots: list[dict]) -> list[dict]:
    return [
        {
            "date": slot["date"],
            "day_of_week": slot["timeslot"]["day_of_week"],
            "start_time": slot["timeslot"]["start_time"],
            "end_time": slot["timeslot"]["end_time"],
            "subject_id": slot["subject"]["id"],
            "subject_name": slot["subject"]["name"],
            "room_name": slot["room"]["name"] if slot["room"] else None,
            "status": _status(slot),
        }
        for slot in slots
    ]
