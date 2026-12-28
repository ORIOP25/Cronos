"""Phase 3 local school acceptance: buildings, availability marks and roles (S19).

The pure rules (sheet readers, building choice, violation checks, role teacher
choice) live at the top with no database access. The async helpers below use the
product services and endpoints, never raw inserts, and reuse the phase 1 load.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from itertools import pairwise
from pathlib import Path
from time import perf_counter
from typing import Any
from zoneinfo import ZoneInfo

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.services.bulk_import_policy import fold_text  # noqa: E402

WEEKDAYS = (0, 1, 2, 3, 4)
PLACEHOLDERS = frozenset({"nao indicado", "n/a", "-", "na"})
_WEEKDAY_PREFIXES = (
    ("segunda", 0),
    ("terca", 1),
    ("quarta", 2),
    ("quinta", 3),
    ("sexta", 4),
    ("sabado", 5),
    ("domingo", 6),
)
_NUMBER_RE = re.compile(r"^[+-]?\d+(?:[.,]\d+)?")
_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::\d{2})?$")
_TRAVEL_SETTINGS_KEY = "folhas_operacionais"
_GRID_SHEET = "09_GRELHAS"
_TRAVEL_SHEET = "10_DESLOCACOES"
_CLASS_DAYS_SHEET = "03_TURMAS"
_PROPOSALS_FILENAME = "Disponibilidades.xlsx"


# --- Pure rules: configuration sheets ---


@dataclass(frozen=True)
class GridPeriod:
    slot: int
    start: time
    end: time
    minutes: int


@dataclass(frozen=True)
class BuildingPlan:
    first_code: str
    codes: tuple[str, ...]
    new_codes: tuple[str, ...]
    class_building: dict[str, str]
    room_building: dict[str, str]
    rooms_kept_in_first_building: int
    class_counts_by_location: dict[str, int]


@dataclass(frozen=True)
class ClassBuildingDayPlan:
    class_code: str
    building_code: str
    weekday: int
    valid_from: date | None
    valid_until: date | None


@dataclass(frozen=True)
class TransportSettings:
    travel_minutes: int | None
    lunch_min_duration_minutes: int | None
    pairs: int


@dataclass(frozen=True)
class Phase3Hooks:
    """Optional phase 4 extensions; ``None`` keeps phase 3 exactly as it was."""

    after_setup: Callable[[Any], Awaitable[dict[str, Any] | None]] | None = None
    after_version: Callable[[Any, int, list[dict[str, Any]]], Awaitable[dict[str, Any]]] | None = (
        None
    )
    skip_blank_mark: Callable[[Mapping[str, Any]], bool] | None = None
    given_out_again: Callable[[], Collection[int]] | None = None


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or fold_text(text) in PLACEHOLDERS:
        return None
    return text


def _flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value == 1
    if isinstance(value, str):
        return value.strip().casefold() in {"true", "1", "sim", "yes"}
    return False


def _int_value(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    match = _NUMBER_RE.match(str(value).strip())
    if not match:
        return None
    number = float(match.group(0).replace(",", "."))
    return int(number) if number.is_integer() else None


def _time_value(value: Any) -> time | None:
    if isinstance(value, datetime):
        return value.time().replace(second=0, microsecond=0)
    if isinstance(value, time):
        return value.replace(second=0, microsecond=0)
    if value is None:
        return None
    match = _TIME_RE.fullmatch(str(value).strip())
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return time(hour, minute)


def _iso_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _optional_text(value)
    if text is None:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _minutes_of_day(value: time) -> int:
    return value.hour * 60 + value.minute


def _format_minutes(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parse_grid_sheet(rows: Any) -> dict[str, tuple[GridPeriod, ...]]:
    """Read ``09_GRELHAS`` into per-location daily periods in ``Linha/slot`` order."""
    grouped: dict[str, list[tuple[int, int, GridPeriod]]] = defaultdict(list)
    for index, row in enumerate(rows or ()):
        if not isinstance(row, Mapping):
            continue
        local = _optional_text(row.get("Local"))
        if local is None:
            continue
        start = _time_value(row.get("Início"))
        end = _time_value(row.get("Fim"))
        if start is None or end is None or end <= start:
            continue
        slot = _int_value(row.get("Linha/slot"))
        slot = index + 1 if slot is None else slot
        minutes = _minutes_of_day(end) - _minutes_of_day(start)
        grouped[fold_text(local)].append((slot, index, GridPeriod(slot, start, end, minutes)))
    result: dict[str, tuple[GridPeriod, ...]] = {}
    for key, items in grouped.items():
        items.sort(key=lambda item: (item[0], item[1]))
        result[key] = tuple(item[2] for item in items)
    return result


def grid_signatures(periods: Sequence[GridPeriod]) -> tuple[tuple[int, time, time], ...]:
    """Weekly grid blocks: the sheet's periods, in order, on Monday to Friday."""
    return tuple((day, period.start, period.end) for day in WEEKDAYS for period in periods)


def parse_transport_settings(rows: Any) -> TransportSettings:
    """Travel and lunch minutes between buildings; incomplete rows are ignored."""
    travel_values: list[int] = []
    lunch_values: list[int] = []
    pairs = 0
    for row in rows or ():
        if not isinstance(row, Mapping):
            continue
        origin = _optional_text(row.get("Origem"))
        destination = _optional_text(row.get("Destino"))
        if origin is None or destination is None:
            continue
        pairs += 1
        travel = _int_value(row.get("Min viagem"))
        lunch = _int_value(row.get("Min almoço"))
        if travel is not None and travel >= 0:
            travel_values.append(travel)
        if lunch is not None and lunch > 0:
            lunch_values.append(lunch)
    return TransportSettings(
        travel_minutes=max(travel_values) if travel_values else None,
        lunch_min_duration_minutes=max(lunch_values) if lunch_values else None,
        pairs=pairs,
    )


def plan_buildings(turmas: Any, salas: Any) -> BuildingPlan:
    """Choose the first building and one building per other location with classes."""
    counts: dict[str, int] = defaultdict(int)
    display: dict[str, str] = {}
    appearance: dict[str, int] = {}
    class_locations: list[tuple[str, str | None]] = []
    for index, row in enumerate(turmas or ()):
        if not isinstance(row, Mapping):
            continue
        code = _optional_text(row.get("codigo"))
        if code is None:
            continue
        local = _optional_text(row.get("local") or row.get("Local"))
        if local is None:
            class_locations.append((code, None))
            continue
        key = fold_text(local)
        display.setdefault(key, local)
        appearance.setdefault(key, index)
        counts[key] += 1
        class_locations.append((code, key))
    if not counts:
        raise ValueError("Configuracao_operacional.json has no class location.")
    first_key = min(counts, key=lambda key: (-counts[key], appearance[key]))
    first_code = display[first_key]
    new_keys = sorted(
        (key for key in counts if key != first_key),
        key=lambda key: appearance[key],
    )
    codes = (first_code, *(display[key] for key in new_keys))
    class_building = {
        code: first_code if key is None else display[key] for code, key in class_locations
    }
    room_building: dict[str, str] = {}
    kept = 0
    for row in salas or ():
        if not isinstance(row, Mapping):
            continue
        name = _optional_text(row.get("codigo"))
        if name is None or not _flag(row.get("ativa")):
            continue
        local = _optional_text(row.get("local") or row.get("Local"))
        key = fold_text(local) if local is not None else None
        if key in counts:
            room_building[name] = display[key]
        else:
            room_building[name] = first_code
            kept += 1
    return BuildingPlan(
        first_code=first_code,
        codes=codes,
        new_codes=tuple(display[key] for key in new_keys),
        class_building=class_building,
        room_building=room_building,
        rooms_kept_in_first_building=kept,
        class_counts_by_location={display[key]: counts[key] for key in appearance if key in counts},
    )


def _weekday(value: Any) -> int | None:
    text = _optional_text(value)
    if text is None:
        return None
    folded = fold_text(text).replace(" ", "-")
    for prefix, number in _WEEKDAY_PREFIXES:
        if folded.startswith(prefix):
            return number
    return None


def plan_class_building_days(rows: Any, plan: BuildingPlan) -> tuple[ClassBuildingDayPlan, ...]:
    """Read ``03_TURMAS`` into class building days with their date bounds."""
    class_home = {
        fold_text(code): (code, building) for code, building in plan.class_building.items()
    }
    building_by_key = {fold_text(code): code for code in plan.codes}
    result: list[ClassBuildingDayPlan] = []
    for row in rows or ():
        if not isinstance(row, Mapping):
            continue
        weekday = _weekday(row.get("Dia"))
        if weekday is None:
            continue
        local = _optional_text(row.get("Local"))
        if local is None:
            continue
        target = building_by_key.get(fold_text(local))
        if target is None:
            raise ValueError(f"03_TURMAS names an unknown building: {local!r}.")
        valid_from = _iso_date(row.get("Válida desde"))
        valid_until = _iso_date(row.get("Válida até"))
        if valid_from is not None and valid_until is not None and valid_until < valid_from:
            raise ValueError("03_TURMAS has a row whose end date is before its start date.")
        turma = _optional_text(row.get("Turma"))
        if turma is not None:
            entry = class_home.get(fold_text(turma))
            if entry is None:
                raise ValueError(f"03_TURMAS names an unknown class: {turma!r}.")
            class_code, home = entry
            if home != target:
                result.append(
                    ClassBuildingDayPlan(class_code, target, weekday, valid_from, valid_until)
                )
            continue
        for class_code, home in plan.class_building.items():
            if home != target:
                result.append(
                    ClassBuildingDayPlan(class_code, target, weekday, valid_from, valid_until)
                )
    return tuple(result)


# --- Pure rules: F3-I01 to F3-I06 violation checks ---


def check_room_buildings(lessons: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """F3-I01: each lesson's room belongs to the building of its class on the date."""
    violations = sum(
        1
        for lesson in lessons
        if lesson.get("room_building_id") is None
        or lesson.get("class_building_id") is None
        or lesson["room_building_id"] != lesson["class_building_id"]
    )
    return {"checked": len(lessons), "violations": violations}


def _dedupe_teacher_lessons(lessons: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """One row per physical lesson of a teacher; the sisters of a joint lesson collapse."""
    by_identity: dict[tuple, dict[str, Any]] = {}
    for lesson in lessons:
        teacher_id = int(lesson["teacher_id"])
        key = (
            teacher_id,
            lesson.get("stable_key") or ("L", lesson.get("lesson_id")),
            lesson["school_date"],
            lesson.get("start_minute", lesson.get("start")),
            lesson.get("end_minute", lesson.get("end")),
        )
        current = by_identity.get(key)
        if current is None or int(lesson.get("lesson_id", 0)) < int(current.get("lesson_id", 0)):
            by_identity[key] = {**lesson, "teacher_id": teacher_id}
    return list(by_identity.values())


def check_teacher_overlaps(lessons: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """F3-I02: no teacher has two lessons overlapping in minutes, in any building."""
    unique = _dedupe_teacher_lessons(lessons)
    by_day: dict[tuple[int, date], list[dict[str, Any]]] = defaultdict(list)
    for lesson in unique:
        by_day[(lesson["teacher_id"], lesson["school_date"])].append(lesson)
    violations = 0
    for rows in by_day.values():
        rows.sort(
            key=lambda row: (row["start_minute"], row["end_minute"], str(row.get("lesson_id")))
        )
        for earlier_index, earlier in enumerate(rows):
            for later in rows[earlier_index + 1 :]:
                if (
                    earlier["start_minute"] < later["end_minute"]
                    and later["start_minute"] < earlier["end_minute"]
                ):
                    violations += 1
    return {"checked": len(unique), "violations": violations}


def _interval_free(intervals: Sequence[tuple[int, int]], start: int, end: int) -> bool:
    return all(not (left < end and start < right) for left, right in intervals)


def _continuous_break_minutes(
    occupied: Sequence[tuple[int, int]], window_start: int, window_end: int
) -> int:
    cursor = window_start
    longest = 0
    for occupied_start, occupied_end in sorted(occupied):
        if occupied_end <= window_start:
            continue
        if occupied_start >= window_end:
            break
        if occupied_start > cursor:
            longest = max(longest, occupied_start - cursor)
        cursor = max(cursor, min(occupied_end, window_end))
    return max(longest, window_end - cursor)


def alternation_week_for(day: date, start: date | None) -> int:
    """Week 1 or 2 of a date from the teacher's start date; no start means week 1."""
    if start is None:
        return 1
    monday = day - timedelta(days=day.weekday())
    start_monday = start - timedelta(days=start.weekday())
    return ((monday - start_monday).days // 7) % 2 + 1


def _travel_options(
    switches: Sequence[tuple[Mapping[str, Any], Mapping[str, Any]]], travel_minutes: int
) -> tuple[tuple[tuple[int, int], ...], ...]:
    if len(switches) != 1 or travel_minutes <= 0:
        return ((),)
    previous, following = switches[0]
    gap = int(following["start_minute"]) - int(previous["end_minute"])
    if gap < travel_minutes:
        return ((),)
    early = int(previous["end_minute"])
    late = int(following["start_minute"]) - travel_minutes
    options: list[tuple[tuple[int, int], ...]] = [((early, early + travel_minutes),)]
    if late != early:
        options.append(((late, late + travel_minutes),))
    return tuple(options)


def check_building_travel(
    lessons: Sequence[Mapping[str, Any]],
    *,
    travel_minutes: int,
    lunch_rule: Mapping[str, int] | None,
    dispensed_teacher_ids: Sequence[int] | set[int] = (),
    lunch_preferences: Sequence[tuple[int, int, int, int]] = (),
    alternation_starts: Mapping[int, date | None] | None = None,
) -> dict[str, int]:
    """F3-I03: one building switch per day, the full travel gap and the whole lunch.

    ``lunch_rule`` holds ``window_start``, ``window_end`` and ``minimum_minutes``
    in local minutes. ``lunch_preferences`` holds ``(teacher_id, weekday, week,
    start_minute)``; the teacher's own lunch lasts ``minimum_minutes``. On a travel
    day the travel interval is occupied beside the lessons for the lunch rule.
    """
    unique = _dedupe_teacher_lessons(lessons)
    by_day: dict[tuple[int, date], list[dict[str, Any]]] = defaultdict(list)
    for lesson in unique:
        by_day[(int(lesson["teacher_id"]), lesson["school_date"])].append(lesson)
    dispensed = set(dispensed_teacher_ids)
    starts = alternation_starts or {}
    preferences: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
    for teacher_id, weekday, week, start in lunch_preferences:
        preferences[int(teacher_id)].append((int(weekday), int(week), int(start)))
    violations = 0
    two_building_days = 0
    lunch_checked = 0
    for (teacher_id, school_date), rows in by_day.items():
        rows.sort(
            key=lambda row: (row["start_minute"], row["end_minute"], str(row.get("lesson_id")))
        )
        if len({row.get("building_id") for row in rows if row.get("building_id") is not None}) > 1:
            two_building_days += 1
        day_ok = True
        switches = [
            (previous, following)
            for previous, following in pairwise(rows)
            if previous.get("building_id") is not None
            and following.get("building_id") is not None
            and previous["building_id"] != following["building_id"]
        ]
        if len(switches) > 1:
            day_ok = False
        for previous, following in switches:
            gap = int(following["start_minute"]) - int(previous["end_minute"])
            if 0 <= gap < travel_minutes:
                day_ok = False
        options = _travel_options(switches, travel_minutes)
        if lunch_rule is not None and teacher_id not in dispensed:
            lunch_checked += 1
            minimum = int(lunch_rule["minimum_minutes"])
            window_start = int(lunch_rule["window_start"])
            window_end = int(lunch_rule["window_end"])
            intervals = [(row["start_minute"], row["end_minute"]) for row in rows]
            week = alternation_week_for(school_date, starts.get(teacher_id))
            own = [
                (start, start + minimum)
                for weekday, lunch_week, start in preferences.get(teacher_id, ())
                if weekday == school_date.weekday() and lunch_week == week
            ]
            if own:
                if switches:
                    ok = any(
                        _interval_free(intervals, start, end)
                        and any(_interval_free(option, start, end) for option in options)
                        for start, end in own
                    )
                else:
                    ok = True
            else:
                ok = any(
                    _continuous_break_minutes([*intervals, *option], window_start, window_end)
                    >= minimum
                    for option in options
                )
            if not ok:
                day_ok = False
        if not day_ok:
            violations += 1
    return {
        "checked": len(by_day),
        "violations": violations,
        "two_building_days": two_building_days,
        "lunch_checked": lunch_checked,
    }


def check_blank_marks(
    records: Sequence[Mapping[str, Any]],
    *,
    submitted_teacher_ids: set[int] | frozenset[int],
    alternation_starts: Mapping[int, date | None],
    marks: set[tuple[int, int, int]] | frozenset[tuple[int, int, int]],
) -> dict[str, int]:
    """F3-I04: no lesson on a timeslot a submitted teacher left blank in that week."""
    checked = 0
    violations = 0
    for record in records:
        teacher_id = int(record["teacher_id"])
        if teacher_id not in submitted_teacher_ids:
            continue
        checked += 1
        week = alternation_week_for(record["school_date"], alternation_starts.get(teacher_id))
        timeslot_id = record.get("timeslot_id")
        if timeslot_id is None or (teacher_id, int(timeslot_id), week) not in marks:
            violations += 1
    return {"checked": checked, "violations": violations}


def _blank_mark_records(
    records: Sequence[Mapping[str, Any]],
    skip_blank_mark: Callable[[Mapping[str, Any]], bool] | None,
) -> list[Mapping[str, Any]]:
    if skip_blank_mark is None:
        return list(records)
    return [record for record in records if not skip_blank_mark(record)]


def check_alternation_weeks(
    records: Sequence[Mapping[str, Any]],
    *,
    alternation_starts: Mapping[int, date | None],
    marks: set[tuple[int, int, int]] | frozenset[tuple[int, int, int]],
) -> dict[str, int]:
    """F3-I05: a lesson of an alternating teacher falls in a week it marked."""
    alternating = {
        int(teacher_id): start
        for teacher_id, start in alternation_starts.items()
        if start is not None
    }
    checked = 0
    violations = 0
    for record in records:
        teacher_id = int(record["teacher_id"])
        if teacher_id not in alternating:
            continue
        checked += 1
        week = alternation_week_for(record["school_date"], alternating[teacher_id])
        timeslot_id = record.get("timeslot_id")
        if timeslot_id is None or (teacher_id, int(timeslot_id), week) not in marks:
            violations += 1
    return {"checked": checked, "violations": violations, "teachers_checked": len(alternating)}


def check_protected_overlaps(
    lessons: Sequence[Mapping[str, Any]],
    *,
    protected_slots: Sequence[Mapping[str, Any]],
    meetings: Sequence[Mapping[str, Any]],
) -> dict[str, int]:
    """F3-I06: no lesson overlaps a protected role slot or a meeting of its teacher.

    Only the lessons of teachers with a protected slot or a meeting can break the
    rule, so only those count as checked.
    """
    teachers = {int(row["teacher_id"]) for row in (*protected_slots, *meetings)}
    exposed = [lesson for lesson in lessons if int(lesson["teacher_id"]) in teachers]
    meeting_days = {(int(row["teacher_id"]), row["school_date"]) for row in meetings}
    violations = 0
    for lesson in exposed:
        teacher_id = int(lesson["teacher_id"])
        school_date = lesson["school_date"]
        start = int(lesson["start_minute"])
        end = int(lesson["end_minute"])
        overlaps = False
        for slot in protected_slots:
            if (
                int(slot["teacher_id"]) != teacher_id
                or int(slot["weekday"]) != school_date.weekday()
            ):
                continue
            start_week = alternation_week_for(school_date, slot.get("alternation_start"))
            if start_week != int(slot.get("week", 1)):
                continue
            if start < int(slot["end_minute"]) and int(slot["start_minute"]) < end:
                overlaps = True
                break
        if not overlaps:
            for meeting in meetings:
                if (
                    int(meeting["teacher_id"]) == teacher_id
                    and meeting["school_date"] == school_date
                    and start < int(meeting["end_minute"])
                    and int(meeting["start_minute"]) < end
                ):
                    overlaps = True
                    break
        if overlaps:
            violations += 1
    return {
        "checked": len(exposed),
        "violations": violations,
        "protected_slots": len(protected_slots),
        "meetings": len({row["meeting_id"] for row in meetings}),
        "meeting_date_lessons_informative": sum(
            (row["teacher_id"], row["school_date"]) in meeting_days
            for row in _dedupe_teacher_lessons(exposed)
        ),
    }


# --- Pure rules: role teacher, meeting date and trip sample ---


def choose_protected_role_teacher(
    candidates: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    """Most remaining hours among those whose role takes no hour that they need."""
    eligible = []
    for candidate in candidates:
        slots = ordered_marked_slots(candidate["marked_slots"])
        free = [slot for slot in slots if not _overlapping(slot, slots[0])]
        if free and weekly_marked_minutes(free) >= float(candidate["needed_weekly_minutes"]):
            eligible.append(candidate)
    if not eligible:
        return None
    return min(
        eligible, key=lambda item: (-int(item["remaining_minutes"]), int(item["teacher_id"]))
    )


def ordered_marked_slots(slots: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Marked Aulas slots in deterministic grid order."""
    return sorted(
        slots,
        key=lambda item: (
            int(item["day_of_week"]),
            item["start_time"],
            int(item["timeslot_id"]),
        ),
    )


def _interval(slot: Mapping[str, Any]) -> tuple[int, int, int]:
    return (
        int(slot["day_of_week"]),
        _minutes_of_day(slot["start_time"]),
        _minutes_of_day(slot["end_time"]),
    )


def _overlapping(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    day, start, end = _interval(left)
    other_day, other_start, other_end = _interval(right)
    return day == other_day and start < other_end and other_start < end


def weekly_marked_minutes(slots: Sequence[Mapping[str, Any]]) -> int:
    """Union of the marked intervals per weekday over the buildings (W22)."""
    total = 0
    covered: dict[int, int] = defaultdict(int)
    for day, start, end in sorted(map(_interval, slots)):
        total += max(end - max(start, covered[day]), 0)
        covered[day] = max(covered[day], end)
    return total


def choose_meeting_slot(
    slots: Sequence[Mapping[str, Any]], protected: Mapping[str, Any]
) -> Mapping[str, Any]:
    """A marked slot on the weekday with most other marks, so lessons can share the date."""
    free = [slot for slot in slots if not _overlapping(slot, protected)]
    per_day = Counter(day for day, _start, _end in set(map(_interval, free)))
    return max(free, key=lambda slot: per_day[int(slot["day_of_week"])])


def first_date_with_weekday_after(
    start: date, weekday: int, blocked: Collection[date] = frozenset()
) -> date:
    """First school date strictly after ``start`` that falls on ``weekday``."""
    delta = (weekday - start.weekday()) % 7
    first = start + timedelta(days=delta or 7)
    for week in range(53):
        day = first + timedelta(weeks=week)
        if day not in blocked:
            return day
    raise AssertionError("No school day for the meeting in the year after generation starts.")


def sample_building_trips(
    lessons: Sequence[Mapping[str, Any]],
    *,
    max_teachers: int = 2,
    max_days: int = 5,
) -> list[dict[str, Any]]:
    """Human-check sample: up to two travelling teachers, five days each, ids only."""
    by_teacher_day: dict[int, dict[date, list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for lesson in _dedupe_teacher_lessons(lessons):
        by_teacher_day[lesson["teacher_id"]][lesson["school_date"]].append(lesson)
    samples: list[dict[str, Any]] = []
    for teacher_id in sorted(by_teacher_day):
        switch_days = [
            (day, sorted(rows, key=lambda row: (row["start"], row["end"], int(row["lesson_id"]))))
            for day, rows in sorted(by_teacher_day[teacher_id].items())
            if len({row.get("building_id") for row in rows if row.get("building_id") is not None})
            > 1
        ]
        if not switch_days:
            continue
        samples.append(
            {
                "teacher_id": teacher_id,
                "days": [
                    {
                        "date": day.isoformat(),
                        "weekday": day.weekday(),
                        "lessons": [
                            {
                                "lesson_id": int(row["lesson_id"]),
                                "start": row["start"],
                                "end": row["end"],
                                "building_id": row["building_id"],
                            }
                            for row in rows
                        ],
                    }
                    for day, rows in switch_days[:max_days]
                ],
            }
        )
        if len(samples) >= max_teachers:
            break
    return samples


# --- Pure rules: independent proof of the imported marks ---


def parse_workbook_proposals(rows: Sequence[Sequence[Any]]) -> dict[str, Mapping[str, Any]]:
    """Latest submitted payload per teacher, read apart from the import code."""
    latest: dict[str, tuple[datetime, Mapping[str, Any]]] = {}
    for row in rows[1:]:
        if len(row) < 2 or not row[1]:
            continue
        data = json.loads(row[1])
        if data.get("status") != "submitted" or not data["counts"]["met"]:
            continue
        process = str(data["teacherId"]).strip()
        at = datetime.fromisoformat(data["at"])
        if process not in latest or at > latest[process][0]:
            latest[process] = (at, data["payload"])
    return {process: payload for process, (_at, payload) in latest.items()}


def _expected_marks(
    payload: Mapping[str, Any],
    blocks: Mapping[tuple[str, int], int],
    grid_codes: Mapping[str, str],
) -> tuple[Counter, set[tuple[int, str]]]:
    """Marks per (weekday, building, kind) and the (weekday, building) of full days."""
    if payload["mode"] == "total":
        return Counter({(day, code, "main"): n for (code, day), n in blocks.items()}), set()
    cells: dict[tuple[int, str, str], str] = {}
    for cell in payload["cells"]:
        code, _, position = cell["slot"].rpartition("-")
        cells[(cell["day"], grid_codes[fold_text(code)], position)] = cell["kind"]
    cell_codes = {code for _day, code, _position in cells}
    full: set[tuple[int, str]] = set()
    for item in payload["fullDays"]:
        if item.get("site"):
            targets = {grid_codes[fold_text(item["site"])]}
        else:
            targets = cell_codes or {code for code, _day in blocks}
        full.update((item["day"], code) for code in targets)
    marks = Counter((day, code, kind) for (day, code, _position), kind in cells.items())
    for day, code in full:
        explicit = sum(
            1 for cell_day, cell_code, _ in cells if (cell_day, cell_code) == (day, code)
        )
        marks[(day, code, "main")] += max(blocks.get((code, day), 0) - explicit, 0)
    return marks, full


def compare_imported_marks(
    proposals: Mapping[str, Mapping[str, Any]],
    stored: Mapping[str, Counter],
    *,
    blocks: Mapping[tuple[str, int], int],
    grid_codes: Mapping[str, str],
) -> dict[str, Any]:
    """Compare stored marks with the workbook, teacher by teacher.

    ``blocks`` counts the grid blocks per (building, weekday). Explicit cells, full
    days and total mode are totalled apart so none of them hides another.
    """
    totals = {
        group: {"workbook": 0, "stored": 0} for group in ("explicit", "full_days", "total_mode")
    }
    mismatches: dict[str, dict[str, int]] = {}
    differences = 0
    for process, payload in proposals.items():
        expected, full = _expected_marks(payload, blocks, grid_codes)
        found = stored.get(process, Counter())
        for key in {*expected, *found}:
            day, code, kind = key
            if payload["mode"] == "total":
                group = "total_mode"
            else:
                group = "full_days" if (day, code) in full else "explicit"
            totals[group]["workbook"] += expected[key]
            totals[group]["stored"] += found[key]
            if expected[key] != found[key]:
                differences += abs(expected[key] - found[key])
                entry = mismatches.setdefault(f"{day}/{code}/{kind}", {"workbook": 0, "stored": 0})
                entry["workbook"] += expected[key]
                entry["stored"] += found[key]
    return {
        "teachers": len(proposals),
        **totals,
        "differences": differences,
        "mismatches": dict(sorted(mismatches.items())),
    }


# --- Pure rules: hours balance ---


def school_weeks(start: date, end: date, blocked: Collection[date]) -> int:
    """Weeks from ``start`` to ``end`` with at least one school weekday."""
    days = (start + timedelta(days=offset) for offset in range((end - start).days + 1))
    return len(
        {day.isocalendar()[:2] for day in days if day.weekday() in WEEKDAYS and day not in blocked}
    )


def hours_balance(
    *,
    demand: Mapping[tuple[int, int], int],
    placed: Mapping[tuple[int, int], int],
    unplaced: Mapping[tuple[int, int], int],
    teachers: Sequence[Mapping[str, Any]],
    weeks: int,
    together: Mapping[tuple[int, int], int] | None = None,
) -> dict[str, Any]:
    """Every demanded minute of a class module is placed or reported as unplaced.

    Minutes are class hours: a joint lesson counts for each of its classes.
    ``together`` names the assignment of the modules that balance as one subject.
    """
    differences: dict[tuple[int, Any], int] = defaultdict(int)
    for key in {*demand, *placed, *unplaced}:
        subject = (together or {}).get(key)
        account = key if subject is None else (key[0], ("subject", subject))
        differences[account] += demand.get(key, 0) - placed.get(key, 0) - unplaced.get(key, 0)
    unbalanced: dict[str, int] = defaultdict(int)
    for (class_id, _account), difference in differences.items():
        if difference:
            unbalanced[str(class_id)] += abs(difference)
    total, done = sum(demand.values()), sum(placed.values())
    with_demand = [teacher for teacher in teachers if teacher["remaining_minutes"] > 0]
    expected = [
        teacher
        for teacher in with_demand
        if teacher["active"] and teacher["marked_weekly_minutes"] >= 5 * 60
    ]
    bound = sum(
        min(teacher["remaining_minutes"], teacher["marked_weekly_minutes"] * weeks)
        for teacher in with_demand
    )
    return {
        "demand_hours": total / 60,
        "placed_hours": done / 60,
        "unplaced_hours": sum(unplaced.values()) / 60,
        "placed_percent": round(100 * done / total, 1) if total else 0.0,
        "teacher_time_bound_hours": bound / 60,
        "teachers_with_demand": len(with_demand),
        "teachers_with_lessons": sum(teacher["has_lessons"] for teacher in with_demand),
        "teachers_expected_to_teach": len(expected),
        "teachers_without_lessons": sum(not teacher["has_lessons"] for teacher in expected),
        "unbalanced_classes": dict(sorted(unbalanced.items())),
    }


def _require_hours(round_label: str, report: Mapping[str, Any]) -> None:
    if report["unbalanced_classes"] or not report["demand_hours"]:
        raise AssertionError(f"{round_label} hours do not balance: {dict(report)}")
    if report["teachers_without_lessons"] * 10 > report["teachers_expected_to_teach"]:
        raise AssertionError(
            f"{round_label} more than 10 % of the teachers are without lessons: {dict(report)}"
        )


# --- Database steps ---


def _require_proof(
    round_label: str,
    checks: Mapping[str, Mapping[str, Any]],
    *,
    two_buildings: bool = False,
    lunch: bool = False,
) -> None:
    """Every check finds no violation and proves it over something (F3-I05 may not apply)."""
    bad = {
        code: dict(item)
        for code, item in sorted(checks.items())
        if item["violations"]
        or (not item["checked"] and code != "F3-I05")
        or (code == "F3-I06" and not (item["protected_slots"] and item["meetings"]))
        or (code == "F3-I03" and two_buildings and not item["two_building_days"])
        or (code == "F3-I03" and lunch and not item["lunch_checked"])
    }
    if bad:
        raise AssertionError(f"{round_label} invariants violated or checked over nothing: {bad}")


def _school_zone(name: str | None) -> ZoneInfo:
    if not name:
        raise AssertionError("The school has no timezone.")
    return ZoneInfo(name)


async def _replace_building_grid(
    db: Any,
    loaded: Any,
    *,
    building_id: int,
    periods: Sequence[GridPeriod],
    is_first: bool,
) -> int:
    from app.services import grid_version_service
    from app.services.timeslot_service import GridRegenerationPlan, apply_grid_regeneration

    version = await grid_version_service.get_active_grid_version(
        db, loaded.org_id, building_id=building_id
    )
    blocks = (
        list(await grid_version_service.get_version_blocks(db, loaded.org_id, version.id))
        if version is not None
        else []
    )
    if not blocks and is_first:
        blocks = list(await grid_version_service.unversioned_blocks(db, loaded.org_id))
    desired = grid_signatures(periods)
    current = {(block.day_of_week, block.start_time, block.end_time) for block in blocks}
    # The sheet has arbitrary durations and gaps; TimeslotBulkCreate cannot express
    # them, so the product regeneration service receives the exact signatures.
    plan = GridRegenerationPlan(
        organization_id=loaded.org_id,
        building_id=building_id,
        desired_signatures=desired,
        before_grid=tuple(
            {
                "day_of_week": block.day_of_week,
                "start_time": block.start_time,
                "end_time": block.end_time,
            }
            for block in blocks
        ),
        changed=current != set(desired),
        configuration=None,
        configuration_changed=False,
        replaceable_slot_ids=tuple(block.id for block in blocks),
    )
    return await apply_grid_regeneration(db, plan, changed_by_membership_id=loaded.membership_id)


async def _configure_buildings(
    loaded: Any,
    plan: BuildingPlan,
    grids: Mapping[str, tuple[GridPeriod, ...]],
    transport: TransportSettings,
) -> tuple[dict[str, int], dict[str, Any]]:
    from app import schemas
    from app.db.tenant import set_async_tenant_context
    from app.services import building_service, settings_service

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        buildings = await building_service.list_buildings(db, loaded.org_id)
        if len(buildings) != 1:
            raise AssertionError(
                f"Expected one initial building after phase 1, got {len(buildings)}."
            )
        first = buildings[0]
        if first.code != plan.first_code or first.name != plan.first_code:
            await building_service.update_building(
                db,
                first.id,
                schemas.BuildingUpdate(name=plan.first_code, code=plan.first_code),
                loaded.org_id,
                changed_by_membership_id=loaded.membership_id,
            )
        ids: dict[str, int] = {fold_text(first.code): first.id}
        for sort_order, code in enumerate(plan.new_codes, start=1):
            created = await building_service.create_building(
                db,
                schemas.BuildingCreate(
                    name=code, code=code, has_own_grid=True, sort_order=sort_order
                ),
                loaded.org_id,
                changed_by_membership_id=loaded.membership_id,
            )
            ids[fold_text(created.code)] = created.id
        periods_by_building: dict[str, int] = {}
        for index, code in enumerate(plan.codes):
            key = fold_text(code)
            periods = grids.get(key, ())
            if not periods:
                raise AssertionError(f"09_GRELHAS has no periods for building {code}.")
            await _replace_building_grid(
                db,
                loaded,
                building_id=ids[key],
                periods=periods,
                is_first=index == 0,
            )
            periods_by_building[code] = len(grid_signatures(periods))
        if transport.travel_minutes is not None or transport.lunch_min_duration_minutes is not None:
            await settings_service.upsert_grid_settings(
                db,
                loaded.org_id,
                schemas.OrganizationGridSettingsUpsert(
                    travel_minutes=transport.travel_minutes,
                    lunch_min_duration_minutes=transport.lunch_min_duration_minutes,
                ),
                changed_by_membership_id=loaded.membership_id,
            )
        settings = await settings_service.get_grid_settings(db, loaded.org_id)
        await db.commit()
        metrics = {
            "grid_periods_by_building": periods_by_building,
            "travel_pairs": transport.pairs,
            "travel_minutes": (int(settings.travel_minutes) if settings is not None else None),
            "lunch_min_duration_minutes": (
                settings.lunch_min_duration_minutes if settings is not None else None
            ),
        }
        return ids, metrics


async def _move_classes_and_rooms(
    loaded: Any, plan: BuildingPlan, building_ids: Mapping[str, int]
) -> dict[str, int]:
    from sqlalchemy import select

    from app import models, schemas
    from app.db.tenant import set_async_tenant_context
    from app.services import class_service, room_service

    moved_classes = 0
    moved_rooms = 0
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        classes = (
            await db.execute(
                select(
                    models.Class.id,
                    models.Class.name,
                    models.Class.course_id,
                    models.Class.building_id,
                ).where(
                    models.Class.organization_id == loaded.org_id,
                    models.Class.is_archived.is_(False),
                )
            )
        ).all()
        class_by_name = {fold_text(row.name): row for row in classes if row.name}
        for class_code, building_code in plan.class_building.items():
            row = class_by_name.get(fold_text(class_code))
            if row is None:
                raise AssertionError(f"Class {class_code} was not imported by phase 1.")
            target_id = building_ids[fold_text(building_code)]
            if row.building_id == target_id:
                continue
            if row.course_id is None:
                raise AssertionError(f"Class {class_code} has no course.")
            await class_service.update_class_in_course(
                db,
                row.course_id,
                row.id,
                schemas.ClassUpdateInCourse(building_id=target_id),
                loaded.org_id,
                changed_by_membership_id=loaded.membership_id,
            )
            moved_classes += 1
        rooms = (
            await db.execute(
                select(models.Room.id, models.Room.name, models.Room.building_id).where(
                    models.Room.organization_id == loaded.org_id,
                    models.Room.is_archived.is_(False),
                )
            )
        ).all()
        room_by_name = {fold_text(row.name): row for row in rooms if row.name}
        for room_code, building_code in plan.room_building.items():
            row = room_by_name.get(fold_text(room_code))
            if row is None:
                continue
            target_id = building_ids[fold_text(building_code)]
            if row.building_id == target_id:
                continue
            await room_service.update_room(
                db,
                row.id,
                schemas.RoomUpdate(building_id=target_id),
                loaded.org_id,
                changed_by_membership_id=loaded.membership_id,
            )
            moved_rooms += 1
        await db.commit()
    return {"classes_moved": moved_classes, "rooms_moved": moved_rooms}


async def _create_class_building_days(
    loaded: Any, plans: Sequence[ClassBuildingDayPlan], building_ids: Mapping[str, int]
) -> int:
    from sqlalchemy import select

    from app import models, schemas
    from app.db.tenant import set_async_tenant_context
    from app.services import building_service

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        classes = (
            await db.execute(
                select(models.Class.id, models.Class.name).where(
                    models.Class.organization_id == loaded.org_id,
                    models.Class.is_archived.is_(False),
                )
            )
        ).all()
        class_by_name = {fold_text(row.name): row.id for row in classes if row.name}
        for plan in plans:
            class_id = class_by_name.get(fold_text(plan.class_code))
            if class_id is None:
                raise AssertionError(f"Class {plan.class_code} was not imported by phase 1.")
            await building_service.create_class_building_day(
                db,
                loaded.org_id,
                class_id,
                schemas.ClassBuildingDayCreate(
                    building_id=building_ids[fold_text(plan.building_code)],
                    weekday=plan.weekday,
                    valid_from=plan.valid_from,
                    valid_until=plan.valid_until,
                ),
                changed_by_membership_id=loaded.membership_id,
            )
        await db.commit()
    return len(plans)


async def _give_normal_rooms_to_buildings(loaded: Any, building_ids: Mapping[str, int]) -> int:
    from sqlalchemy import select

    from app import models, schemas
    from app.db.tenant import set_async_tenant_context
    from app.services import room_service

    changed = 0
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        normal_ids = set(
            (
                await db.scalars(
                    select(models.SchoolRoomType.id).where(
                        models.SchoolRoomType.organization_id == loaded.org_id,
                        models.SchoolRoomType.is_normal.is_(True),
                        models.SchoolRoomType.is_archived.is_(False),
                    )
                )
            ).all()
        )
        if not normal_ids:
            raise AssertionError("The school has no active Normal room type.")
        normal_type_id = min(normal_ids)
        for building_id in dict.fromkeys(building_ids.values()):
            rooms = (
                await db.scalars(
                    select(models.Room)
                    .where(
                        models.Room.organization_id == loaded.org_id,
                        models.Room.building_id == building_id,
                        models.Room.is_archived.is_(False),
                    )
                    .order_by(models.Room.id)
                )
            ).all()
            if any(room.room_type_id in normal_ids for room in rooms):
                continue
            for room in rooms:
                # The room has one type in this model; the room service keeps its history.
                await room_service.update_room(
                    db,
                    room.id,
                    schemas.RoomUpdate(room_type_id=normal_type_id),
                    loaded.org_id,
                    changed_by_membership_id=loaded.membership_id,
                )
                changed += 1
        await db.commit()
    return changed


async def _import_proposals(loaded: Any) -> dict[str, Any]:
    import scripts.school_acceptance as core
    from app import schemas
    from app.db.tenant import set_async_tenant_context
    from app.services import availability_proposal_import

    path = loaded.sources_dir / _PROPOSALS_FILENAME
    if not path.is_file():
        raise FileNotFoundError(f"Availability proposals workbook not found: {path}")
    request = schemas.AvailabilityProposalRequest(
        file=schemas.BulkImportFilePayload(
            filename=path.name, content_base64=core._encode_b64(path.read_bytes())
        ),
        answers=[],
    )
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        preview = await availability_proposal_import.validate(db, request, loaded.org_id)
        errors = [issue for issue in preview.issues if issue.severity == "error"]
        if preview.questions or errors or not preview.can_commit:
            code_counts: dict[str, int] = defaultdict(int)
            for issue in preview.issues:
                code_counts[issue.code] += 1
            raise AssertionError(
                "Availability proposals preview failed: "
                f"questions={len(preview.questions)} "
                f"issues={dict(sorted(code_counts.items()))}"
            )
        committed = await availability_proposal_import.commit_import(
            db, request, loaded.org_id, loaded.actor
        )
        await db.commit()
    counts = dict(preview.counts)
    return {
        "proposals": int(counts.get("proposals", 0)),
        "teachers": int(counts.get("teachers", 0)),
        "lessons": int(counts.get("lessons", 0)),
        "extras": int(counts.get("extras", 0)),
        "roles": int(counts.get("roles", 0)),
        "full_days": int(counts.get("full_days", 0)),
        "total_mode": int(counts.get("total_mode", 0)),
        "replaced": int(counts.get("replaced", 0)),
        "changed_teachers": int(committed.changed_teachers),
    }


async def _prove_imported_marks(loaded: Any) -> dict[str, Any]:
    """Compare the stored marks with the workbook, without the import rules."""
    from sqlalchemy import select

    from app import models
    from app.db.tenant import set_async_tenant_context
    from app.scheduler.domain.availability_marks import (
        ADDITIONAL_SCORE,
        LESSONS_SCORE,
        ROLES_SCORE,
    )
    from app.services import grid_version_service
    from app.services.workbook_reader import read_workbook

    kinds = {LESSONS_SCORE: "main", ADDITIONAL_SCORE: "extra", ROLES_SCORE: "roles"}
    sheets = read_workbook(
        (loaded.sources_dir / _PROPOSALS_FILENAME).read_bytes(), only={"PROPOSTAS"}
    )
    proposals = parse_workbook_proposals(next(iter(sheets.values())))
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        buildings = (
            await db.scalars(
                select(models.SchoolBuilding)
                .where(models.SchoolBuilding.organization_id == loaded.org_id)
                .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
            )
        ).all()
        today = await grid_version_service.school_today(db, loaded.org_id)
        slots: dict[int, tuple[int, str]] = {}
        for building in buildings:
            if not building.has_own_grid:
                continue
            resolved = await grid_version_service.resolve_grid(
                db, loaded.org_id, today, building_id=building.id
            )
            for block in resolved.blocks:
                slots[block.id] = (block.day_of_week, building.code)
        processes = dict(
            (
                await db.execute(
                    select(models.Teacher.id, models.Teacher.process_number).where(
                        models.Teacher.organization_id == loaded.org_id,
                        models.Teacher.process_number.in_(proposals),
                    )
                )
            ).all()
        )
        stored: dict[str, Counter] = defaultdict(Counter)
        for teacher_id, timeslot_id, score in (
            await db.execute(
                select(
                    models.Availability.teacher_id,
                    models.Availability.timeslot_id,
                    models.Availability.score,
                ).where(
                    models.Availability.organization_id == loaded.org_id,
                    models.Availability.teacher_id.in_(processes),
                )
            )
        ).all():
            if timeslot_id in slots:
                day, code = slots[timeslot_id]
                stored[processes[teacher_id]][(day, code, kinds.get(score, str(score)))] += 1
    first_own = next(building.code for building in buildings if building.has_own_grid)
    return compare_imported_marks(
        proposals,
        stored,
        blocks=Counter((code, day) for day, code in slots.values()),
        grid_codes={
            fold_text(building.code): building.code if building.has_own_grid else first_own
            for building in buildings
        },
    )


async def _create_protected_role_and_meeting(
    loaded: Any, *, generation_start: date
) -> dict[str, Any]:
    from sqlalchemy import func, select

    from app import models, schemas
    from app.db.tenant import set_async_tenant_context
    from app.scheduler.domain.availability_marks import LESSONS_SCORE
    from app.scheduler.infrastructure.snapshot import _load_blocked_dates
    from app.services import (
        foundation_service,
        meeting_service,
        progression_service,
        role_service,
    )

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        await foundation_service.ensure_default_role_types(db, loaded.org_id)
        active_ids = set(
            (
                await db.scalars(
                    select(models.Teacher.id)
                    .join(
                        models.OrganizationMembership,
                        models.OrganizationMembership.id
                        == models.Teacher.organization_membership_id,
                    )
                    .where(
                        models.Teacher.organization_id == loaded.org_id,
                        models.OrganizationMembership.organization_id == loaded.org_id,
                        models.OrganizationMembership.lifecycle_status
                        == models.MembershipLifecycleStatus.active,
                        models.OrganizationMembership.can_teach.is_(True),
                    )
                )
            ).all()
        )
        progression = await progression_service.get_progression(db, loaded.org_id)
        timeslots = {
            slot.id: slot
            for slot in (
                await db.scalars(
                    select(models.Timeslot).where(models.Timeslot.organization_id == loaded.org_id)
                )
            ).all()
        }
        mark_rows = (
            await db.execute(
                select(models.Availability.teacher_id, models.Availability.timeslot_id).where(
                    models.Availability.organization_id == loaded.org_id,
                    models.Availability.week == 1,
                    models.Availability.score == LESSONS_SCORE,
                )
            )
        ).all()
        marked_by_teacher: dict[int, set[int]] = defaultdict(set)
        for teacher_id, timeslot_id in mark_rows:
            if timeslot_id in timeslots:
                marked_by_teacher[teacher_id].add(timeslot_id)

        def _slot_view(timeslot_id: int) -> dict[str, Any]:
            slot = timeslots[timeslot_id]
            return {
                "timeslot_id": slot.id,
                "day_of_week": slot.day_of_week,
                "start_time": slot.start_time,
                "end_time": slot.end_time,
            }

        candidates = []
        for row in progression.teachers:
            teacher_id = int(row.teacher_id)
            needed = row.required_weekly_hours
            if (
                teacher_id not in active_ids
                or row.remaining_minutes <= 0
                or needed is None
                or needed <= 0
            ):
                continue
            marked_slots = [
                _slot_view(timeslot_id) for timeslot_id in marked_by_teacher.get(teacher_id, ())
            ]
            candidates.append(
                {
                    "teacher_id": teacher_id,
                    "remaining_minutes": int(row.remaining_minutes),
                    "needed_weekly_minutes": float(needed) * 60.0,
                    "marked_slots": marked_slots,
                }
            )
        chosen = choose_protected_role_teacher(candidates)
        if chosen is None:
            raise AssertionError(
                "No active teacher with modules has Aulas hours to spare for a protected role."
            )
        teacher_id = int(chosen["teacher_id"])
        ordered_slots = ordered_marked_slots(chosen["marked_slots"])
        protected_slot = ordered_slots[0]
        role_type_id = await db.scalar(
            select(models.SchoolRoleType.id).where(
                models.SchoolRoleType.organization_id == loaded.org_id,
                models.SchoolRoleType.code == "OUTROS",
                models.SchoolRoleType.is_archived.is_(False),
            )
        )
        if role_type_id is None:
            role_type_id = await db.scalar(
                select(models.SchoolRoleType.id)
                .where(
                    models.SchoolRoleType.organization_id == loaded.org_id,
                    models.SchoolRoleType.is_archived.is_(False),
                )
                .order_by(models.SchoolRoleType.sort_order, models.SchoolRoleType.id)
                .limit(1)
            )
        if role_type_id is None:
            raise AssertionError("The school has no active role type.")
        role = await role_service.create_teacher_role(
            db,
            loaded.org_id,
            teacher_id,
            schemas.TeacherRoleCreate(
                role_type_id=role_type_id,
                annual_minutes=60,
                protected=True,
                slots=[
                    schemas.TeacherRoleSlotWrite(
                        timeslot_id=int(protected_slot["timeslot_id"]), week=1
                    )
                ],
            ),
            changed_by_membership_id=loaded.membership_id,
        )
        meeting_slot = choose_meeting_slot(ordered_slots, protected_slot)
        year = await db.scalar(
            select(models.SchedulerSchoolYear).where(
                models.SchedulerSchoolYear.organization_id == loaded.org_id,
                models.SchedulerSchoolYear.is_active.is_(True),
            )
        )
        school_blocked, class_blocked = await _load_blocked_dates(
            db, loaded.org_id, year.start_date.year
        )
        teacher_class_ids = await db.scalars(
            select(models.ClassSubjectLink.class_id)
            .join(
                models.class_subject_module,
                models.class_subject_module.c.class_subject_link_id == models.ClassSubjectLink.id,
            )
            .where(
                models.ClassSubjectLink.organization_id == loaded.org_id,
                func.coalesce(
                    models.class_subject_module.c.teacher_id, models.ClassSubjectLink.teacher_id
                )
                == teacher_id,
            )
        )
        blocked = set(school_blocked)
        for class_id in set(teacher_class_ids.all()):
            blocked |= class_blocked.get(class_id, frozenset())
        meeting_date = first_date_with_weekday_after(
            generation_start, int(meeting_slot["day_of_week"]), blocked
        )
        meeting = await meeting_service.create_meeting(
            db,
            loaded.org_id,
            schemas.SchoolMeetingCreate(
                title="Reunião de aceitação",
                date=meeting_date,
                start_time=meeting_slot["start_time"],
                end_time=meeting_slot["end_time"],
                participant_mode="LISTED",
                teacher_ids=[teacher_id],
            ),
            changed_by_membership_id=loaded.membership_id,
        )
        await db.commit()
        return {
            "protected_role": {
                "role_id": int(role.id),
                "teacher_id": teacher_id,
                "timeslot_id": int(protected_slot["timeslot_id"]),
                "weekday": int(protected_slot["day_of_week"]),
                "start": protected_slot["start_time"].strftime("%H:%M"),
                "end": protected_slot["end_time"].strftime("%H:%M"),
                "remaining_minutes": int(chosen["remaining_minutes"]),
                "needed_weekly_minutes": float(chosen["needed_weekly_minutes"]),
                "marked_weekly_minutes": weekly_marked_minutes(chosen["marked_slots"]),
            },
            "meeting": {
                "meeting_id": int(meeting.id),
                "teacher_id": teacher_id,
                "date": meeting_date.isoformat(),
                "weekday": meeting_date.weekday(),
                "start": meeting_slot["start_time"].strftime("%H:%M"),
                "end": meeting_slot["end_time"].strftime("%H:%M"),
                "timeslot_id": int(meeting_slot["timeslot_id"]),
            },
        }


async def _w01_metrics(loaded: Any) -> dict[str, Any]:
    """W01: modules whose teacher is inactive or missing, with their hours."""
    from sqlalchemy import func, select

    from app import models
    from app.db.tenant import set_async_tenant_context

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        active_ids = set(
            (
                await db.scalars(
                    select(models.Teacher.id)
                    .join(
                        models.OrganizationMembership,
                        models.OrganizationMembership.id
                        == models.Teacher.organization_membership_id,
                    )
                    .where(
                        models.Teacher.organization_id == loaded.org_id,
                        models.OrganizationMembership.organization_id == loaded.org_id,
                        models.OrganizationMembership.lifecycle_status
                        == models.MembershipLifecycleStatus.active,
                        models.OrganizationMembership.can_teach.is_(True),
                    )
                )
            ).all()
        )
        rows = (
            await db.execute(
                select(
                    models.class_subject_module.c.teacher_id,
                    models.ClassSubjectLink.teacher_id,
                    func.coalesce(
                        models.class_subject_module.c.required_minutes,
                        models.Module.required_minutes,
                    ),
                )
                .select_from(models.class_subject_module)
                .join(
                    models.ClassSubjectLink,
                    (
                        models.ClassSubjectLink.id
                        == models.class_subject_module.c.class_subject_link_id
                    )
                    & (models.ClassSubjectLink.organization_id == loaded.org_id),
                )
                .join(
                    models.Class,
                    (models.Class.id == models.ClassSubjectLink.class_id)
                    & (models.Class.organization_id == loaded.org_id),
                )
                .join(
                    models.Module,
                    (models.Module.id == models.class_subject_module.c.module_id)
                    & (models.Module.organization_id == loaded.org_id),
                )
                .where(
                    models.class_subject_module.c.organization_id == loaded.org_id,
                    models.Class.is_archived.is_(False),
                    models.ClassSubjectLink.grade_level == models.Class.grade_level,
                )
            )
        ).all()
    missing = 0
    inactive = 0
    minutes = 0
    for module_teacher, link_teacher, required_minutes in rows:
        teacher_id = module_teacher if module_teacher is not None else link_teacher
        if teacher_id is None:
            missing += 1
        elif teacher_id not in active_ids:
            inactive += 1
        else:
            continue
        minutes += int(required_minutes or 0)
    total = missing + inactive
    return {
        "modules_inactive_or_missing_teacher": total,
        "hours_inactive_or_missing_teacher": minutes / 60.0,
        "modules_missing_teacher": missing,
        "modules_inactive_teacher": inactive,
    }


async def _preflight_metrics(loaded: Any) -> dict[str, Any]:
    from app.db.tenant import set_async_tenant_context
    from app.services.preflight_service import PreflightService

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        report = await PreflightService(db).evaluate(
            organization_id=loaded.org_id, resolve_fingerprint=False
        )
    counts: dict[str, int] = defaultdict(int)
    blocker_codes: set[str] = set()
    warning_codes: set[str] = set()
    for issue in report.issues:
        counts[issue.code] += 1
        if issue.severity == "BLOCKER":
            blocker_codes.add(issue.code)
        else:
            warning_codes.add(issue.code)
    return {
        "status": report.status,
        "blocking": report.status == "BLOCKED",
        "issues_total": len(report.issues),
        "issues_by_code": dict(sorted(counts.items())),
        "blocker_codes": sorted(blocker_codes),
        "warning_codes": sorted(warning_codes),
    }


async def _generate_via_api(loaded: Any, *, idempotency_key: str) -> dict[str, Any]:
    """Queue generation through POST /scheduler/generate, then run the worker in-process."""
    from httpx import ASGITransport, AsyncClient

    import scripts.school_acceptance as core
    from app import main as app_main
    from app.api import deps
    from app.config import settings
    from app.db.tenant import set_async_tenant_context

    app = app_main.app

    class _NoopDispatcher:
        def dispatch(self, *, organization_id: int, job_id: int, task_id: str) -> None:
            return None

    async def _override_get_db():
        async with loaded.session_factory() as session:
            await set_async_tenant_context(session, loaded.org_id)
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    def _override_actor():
        return loaded.actor

    overrides = {
        deps.get_db: _override_get_db,
        deps.get_current_active_user: _override_actor,
        deps.get_current_active_admin: _override_actor,
        deps.get_scheduler_task_dispatcher: _NoopDispatcher,
    }
    for key, value in overrides.items():
        app.dependency_overrides[key] = value
    api = settings.API_V1_STR
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://acceptance.local"
        ) as client:
            status_response = await client.get(f"{api}/scheduler/status")
            if status_response.status_code != 200:
                raise AssertionError(
                    f"Scheduler status failed with HTTP {status_response.status_code}."
                )
            revision = int(status_response.json()["revisions"]["input"])
            response = await client.post(
                f"{api}/scheduler/generate",
                json={
                    "idempotency_key": idempotency_key,
                    "expected_input_revision": revision,
                },
            )
            if response.status_code != 202:
                code = "unknown"
                try:
                    detail = response.json().get("detail")
                    if isinstance(detail, dict):
                        code = str(detail.get("code") or code)
                except (ValueError, TypeError):
                    pass
                raise AssertionError(
                    f"Generate endpoint rejected the request: HTTP {response.status_code} "
                    f"code={code}."
                )
            job_id = int(response.json()["job"]["id"])
    finally:
        for key in overrides:
            app.dependency_overrides.pop(key, None)
    return await core._run_worker_job(loaded, job_id)


async def _check_version(
    loaded: Any,
    *,
    version_id: int,
    skip_blank_mark: Callable[[Mapping[str, Any]], bool] | None = None,
) -> tuple[dict[str, dict[str, int]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Count F3-I01 to F3-I06 on the lessons of one version with our own queries."""
    from sqlalchemy import and_, select

    from app import models
    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure.models import CurricularAssignment, SchedulerLessonV1
    from app.services import building_service, grid_version_service, meeting_service

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        zone_name = await db.scalar(
            select(models.SchedulerSchoolYear.timezone)
            .where(
                models.SchedulerSchoolYear.organization_id == loaded.org_id,
                models.SchedulerSchoolYear.is_active.is_(True),
            )
            .limit(1)
        )
        zone = _school_zone(zone_name)
        lesson_rows = (
            await db.execute(
                select(
                    SchedulerLessonV1.id,
                    SchedulerLessonV1.assignment_id,
                    SchedulerLessonV1.teacher_id,
                    SchedulerLessonV1.room_id,
                    SchedulerLessonV1.school_date,
                    SchedulerLessonV1.starts_at,
                    SchedulerLessonV1.ends_at,
                    SchedulerLessonV1.stable_key,
                )
                .where(
                    SchedulerLessonV1.organization_id == loaded.org_id,
                    SchedulerLessonV1.version_id == version_id,
                )
                .order_by(SchedulerLessonV1.id)
            )
        ).all()
        assignment_class = {
            int(assignment_id): int(class_id)
            for assignment_id, class_id in (
                await db.execute(
                    select(CurricularAssignment.id, CurricularAssignment.class_id).where(
                        CurricularAssignment.organization_id == loaded.org_id
                    )
                )
            ).all()
        }
        class_home = {
            int(class_id): int(building_id)
            for class_id, building_id in (
                await db.execute(
                    select(models.Class.id, models.Class.building_id).where(
                        models.Class.organization_id == loaded.org_id
                    )
                )
            ).all()
        }
        days_by_class: dict[int, list[Any]] = defaultdict(list)
        for day in (
            await db.scalars(
                select(models.ClassBuildingDay)
                .where(models.ClassBuildingDay.organization_id == loaded.org_id)
                .order_by(models.ClassBuildingDay.id)
            )
        ).all():
            days_by_class[day.class_id].append(day)
        room_building = {
            int(room_id): int(building_id)
            for room_id, building_id in (
                await db.execute(
                    select(models.Room.id, models.Room.building_id).where(
                        models.Room.organization_id == loaded.org_id
                    )
                )
            ).all()
        }
        grid_building_ids = {
            int(building_id)
            for building_id, has_own_grid in (
                await db.execute(
                    select(models.SchoolBuilding.id, models.SchoolBuilding.has_own_grid).where(
                        models.SchoolBuilding.organization_id == loaded.org_id
                    )
                )
            ).all()
            if has_own_grid
        }
        today = await grid_version_service.school_today(db, loaded.org_id)
        slot_by_signature: dict[tuple[int, int, time, time], int] = {}
        for building_id in sorted(grid_building_ids):
            resolved = await grid_version_service.resolve_grid(
                db, loaded.org_id, today, building_id=building_id
            )
            for block in resolved.blocks:
                slot_by_signature[
                    (building_id, block.day_of_week, block.start_time, block.end_time)
                ] = int(block.id)
        teacher_rows = (
            await db.execute(
                select(
                    models.Teacher.id,
                    models.Teacher.availability_submitted,
                    models.Teacher.availability_alternation_start,
                    models.Teacher.lunch_required,
                ).where(models.Teacher.organization_id == loaded.org_id)
            )
        ).all()
        submitted = {int(row.id) for row in teacher_rows if row.availability_submitted}
        alternation = {int(row.id): row.availability_alternation_start for row in teacher_rows}
        dispensed = {int(row.id) for row in teacher_rows if not row.lunch_required}
        all_teacher_ids = [int(row.id) for row in teacher_rows]
        marks = {
            (int(teacher_id), int(timeslot_id), int(week))
            for teacher_id, timeslot_id, week in (
                await db.execute(
                    select(
                        models.Availability.teacher_id,
                        models.Availability.timeslot_id,
                        models.Availability.week,
                    ).where(models.Availability.organization_id == loaded.org_id)
                )
            ).all()
        }
        lunch_preferences = [
            (
                int(row.teacher_id),
                int(row.weekday),
                int(row.week),
                _minutes_of_day(row.start_time),
            )
            for row in (
                await db.scalars(
                    select(models.TeacherLunchPreference).where(
                        models.TeacherLunchPreference.organization_id == loaded.org_id
                    )
                )
            ).all()
        ]
        settings_row = await db.scalar(
            select(models.OrganizationGridSettings).where(
                models.OrganizationGridSettings.organization_id == loaded.org_id
            )
        )
        lunch_rule = None
        if (
            settings_row is not None
            and settings_row.lunch_window_start is not None
            and settings_row.lunch_window_end is not None
            and settings_row.lunch_min_duration_minutes is not None
        ):
            lunch_rule = {
                "window_start": _minutes_of_day(settings_row.lunch_window_start),
                "window_end": _minutes_of_day(settings_row.lunch_window_end),
                "minimum_minutes": int(settings_row.lunch_min_duration_minutes),
            }
        travel_minutes = int(settings_row.travel_minutes) if settings_row is not None else 30
        protected_slots = [
            {
                "teacher_id": int(teacher_id),
                "weekday": int(weekday),
                "start_minute": _minutes_of_day(start_time),
                "end_minute": _minutes_of_day(end_time),
                "week": int(week),
                "alternation_start": alternation.get(int(teacher_id)),
            }
            for teacher_id, week, weekday, start_time, end_time in (
                await db.execute(
                    select(
                        models.TeacherRole.teacher_id,
                        models.TeacherRoleSlot.week,
                        models.Timeslot.day_of_week,
                        models.Timeslot.start_time,
                        models.Timeslot.end_time,
                    )
                    .join(
                        models.TeacherRole,
                        and_(
                            models.TeacherRole.organization_id == loaded.org_id,
                            models.TeacherRole.id == models.TeacherRoleSlot.teacher_role_id,
                        ),
                    )
                    .join(
                        models.Timeslot,
                        and_(
                            models.Timeslot.organization_id == loaded.org_id,
                            models.Timeslot.id == models.TeacherRoleSlot.timeslot_id,
                        ),
                    )
                    .where(
                        models.TeacherRoleSlot.organization_id == loaded.org_id,
                        models.TeacherRole.protected.is_(True),
                    )
                )
            ).all()
        ]
        meeting_rows = (
            await db.scalars(
                select(models.SchoolMeeting)
                .where(models.SchoolMeeting.organization_id == loaded.org_id)
                .order_by(models.SchoolMeeting.id)
            )
        ).all()
        listed_by_meeting: dict[int, set[int]] = defaultdict(set)
        for meeting_id, teacher_id in (
            await db.execute(
                select(
                    models.SchoolMeetingTeacher.meeting_id,
                    models.SchoolMeetingTeacher.teacher_id,
                ).where(models.SchoolMeetingTeacher.organization_id == loaded.org_id)
            )
        ).all():
            listed_by_meeting[int(meeting_id)].add(int(teacher_id))
        meetings: list[dict[str, Any]] = []
        for meeting in meeting_rows:
            for teacher_id in meeting_service.resolve_participant_teacher_ids(
                meeting.participant_mode,
                list(listed_by_meeting.get(meeting.id, ())),
                all_teacher_ids,
            ):
                meetings.append(
                    {
                        "meeting_id": meeting.id,
                        "teacher_id": teacher_id,
                        "school_date": meeting.date,
                        "start_minute": _minutes_of_day(meeting.start_time),
                        "end_minute": _minutes_of_day(meeting.end_time),
                    }
                )

    records: list[dict[str, Any]] = []
    trip_lessons: list[dict[str, Any]] = []
    for row in lesson_rows:
        class_id = assignment_class.get(int(row.assignment_id))
        if class_id is None:
            raise AssertionError(f"Lesson {row.id} has no class assignment.")
        home_building_id = class_home.get(class_id)
        class_building_id = building_service.resolve_class_building_id(
            home_building_id, days_by_class.get(class_id, ()), row.school_date
        )
        room_building_id = room_building.get(int(row.room_id))
        grid_building_id = class_building_id
        if grid_building_id not in grid_building_ids:
            grid_building_id = (
                home_building_id if home_building_id in grid_building_ids else class_building_id
            )
        local_start = row.starts_at.astimezone(zone)
        local_end = row.ends_at.astimezone(zone)
        start_minute = local_start.hour * 60 + local_start.minute
        end_minute = local_end.hour * 60 + local_end.minute
        timeslot_id = slot_by_signature.get(
            (
                grid_building_id,
                row.school_date.weekday(),
                time(local_start.hour, local_start.minute),
                time(local_end.hour, local_end.minute),
            )
        )
        lesson_building_id = room_building_id if room_building_id is not None else class_building_id
        records.append(
            {
                "lesson_id": int(row.id),
                "assignment_id": int(row.assignment_id),
                "class_id": class_id,
                "teacher_id": int(row.teacher_id),
                "room_id": int(row.room_id),
                "school_date": row.school_date,
                "start_minute": start_minute,
                "end_minute": end_minute,
                "building_id": lesson_building_id,
                "stable_key": row.stable_key,
                "timeslot_id": timeslot_id,
                "class_building_id": class_building_id,
                "room_building_id": room_building_id,
            }
        )
        trip_lessons.append(
            {
                "lesson_id": int(row.id),
                "teacher_id": int(row.teacher_id),
                "school_date": row.school_date,
                "weekday": row.school_date.weekday(),
                "start": _format_minutes(start_minute),
                "end": _format_minutes(end_minute),
                "building_id": lesson_building_id,
                "stable_key": row.stable_key,
            }
        )
    violations = {
        "F3-I01": check_room_buildings(records),
        "F3-I02": check_teacher_overlaps(records),
        "F3-I03": check_building_travel(
            records,
            travel_minutes=travel_minutes,
            lunch_rule=lunch_rule,
            dispensed_teacher_ids=dispensed,
            lunch_preferences=lunch_preferences,
            alternation_starts=alternation,
        ),
        "F3-I04": check_blank_marks(
            _blank_mark_records(records, skip_blank_mark),
            submitted_teacher_ids=submitted,
            alternation_starts=alternation,
            marks=marks,
        ),
        "F3-I05": check_alternation_weeks(records, alternation_starts=alternation, marks=marks),
        "F3-I06": check_protected_overlaps(
            records, protected_slots=protected_slots, meetings=meetings
        ),
    }
    return violations, sample_building_trips(trip_lessons), records


async def _absence_minutes(db: Any, org: int, version_id: int) -> tuple[set[int], Counter]:
    """Lessons that their teacher missed, and minutes of the substitutions still to give.

    A generation plans the hours of a missed lesson again, and takes the hours of a planned
    substitution from the class and module of the substitute.
    """
    from sqlalchemy import and_, select

    from app import models
    from app.scheduler.infrastructure.models import SchedulerLessonLogV1, SchedulerLessonV1

    block = models.OperationalScheduleBlock
    rows = await db.execute(
        select(
            SchedulerLessonV1.id, SchedulerLessonV1.credit_minutes, block.class_id, block.module_id
        )
        .join(
            SchedulerLessonLogV1,
            and_(
                SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.id,
                SchedulerLessonLogV1.organization_id == org,
            ),
        )
        .outerjoin(
            block,
            and_(
                block.source_v1_lesson_log_id == SchedulerLessonLogV1.id,
                block.organization_id == org,
                block.status == models.OperationalBlockStatus.ACTIVE,
                block.execution_status != models.OperationalBlockExecutionStatus.COMPLETED,
            ),
        )
        .where(
            SchedulerLessonV1.organization_id == org,
            SchedulerLessonV1.version_id == version_id,
            SchedulerLessonLogV1.status == "OCCURRENCE",
        )
    )
    missed: set[int] = set()
    substituted: Counter = Counter()
    for lesson_id, minutes, class_id, module_id in rows:
        missed.add(lesson_id)
        if class_id is not None:
            substituted[(class_id, module_id)] += minutes
    return missed, substituted


async def _hours_report(
    loaded: Any,
    *,
    version_id: int,
    start: date,
    to_hard_end: bool,
    replanned: bool = False,
    given_out_again: Collection[int] = (),
) -> dict[str, Any]:
    """Read demand from the curricular tables, apart from the engine, and balance it.

    ``replanned``: the version comes from a generation after the absences on it.
    ``given_out_again``: assignments with a lost lesson and an edit by hand. Their modules
    moved on, proven minute by minute by the caller, so only the subject balances here.
    """
    from sqlalchemy import func, select

    from app import models
    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure.models import (
        CurricularAssignment,
        CurricularExecution,
        CurricularExecutionCredit,
        CurricularRequirement,
        SchedulerLessonSliceV1,
        SchedulerLessonV1,
        SchedulerVersionUnplacedV1,
    )
    from app.scheduler.infrastructure.snapshot import _load_blocked_dates
    from app.services import grid_version_service

    org = loaded.org_id
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, org)
        year = await db.scalar(
            select(models.SchedulerSchoolYear).where(
                models.SchedulerSchoolYear.organization_id == org,
                models.SchedulerSchoolYear.is_active.is_(True),
            )
        )
        assignments = {
            row.id: row
            for row in await db.scalars(
                select(CurricularAssignment).where(
                    CurricularAssignment.organization_id == org,
                    CurricularAssignment.school_year_id == year.id,
                )
            )
        }
        credited = {
            (assignment_id, module_id): int(minutes)
            for assignment_id, module_id, minutes in (
                await db.execute(
                    select(
                        CurricularExecution.assignment_id,
                        CurricularExecutionCredit.module_id,
                        func.sum(CurricularExecutionCredit.delta_minutes),
                    )
                    .join(
                        CurricularExecutionCredit,
                        CurricularExecutionCredit.execution_id == CurricularExecution.id,
                    )
                    .where(
                        CurricularExecution.organization_id == org,
                        CurricularExecutionCredit.organization_id == org,
                    )
                    .group_by(
                        CurricularExecution.assignment_id, CurricularExecutionCredit.module_id
                    )
                )
            ).all()
        }
        requirements = (
            await db.scalars(
                select(CurricularRequirement).where(
                    CurricularRequirement.organization_id == org,
                    CurricularRequirement.assignment_id.in_(assignments),
                    CurricularRequirement.planned.is_(True),
                )
            )
        ).all()
        members = models.joint_lesson_group_member.c
        modules = models.joint_lesson_group_module.c
        joint = {
            (class_id, module_id): group_id
            for class_id, module_id, group_id in (
                await db.execute(
                    select(models.ClassSubjectLink.class_id, modules.module_id, members.group_id)
                    .join(
                        models.joint_lesson_group_member,
                        members.class_subject_link_id == models.ClassSubjectLink.id,
                    )
                    .join(models.joint_lesson_group_module, modules.group_id == members.group_id)
                    .where(models.ClassSubjectLink.organization_id == org)
                )
            ).all()
        }
        placed: dict[tuple[int, int], int] = defaultdict(int)
        missed: set[int] = set()
        if replanned:
            missed, substituted = await _absence_minutes(db, org, version_id)
            placed.update(substituted)
        lesson_teachers: set[int] = set()
        for lesson_id, assignment_id, teacher_id, module_id, minutes in (
            await db.execute(
                select(
                    SchedulerLessonV1.id,
                    SchedulerLessonV1.assignment_id,
                    SchedulerLessonV1.teacher_id,
                    SchedulerLessonSliceV1.module_id,
                    SchedulerLessonSliceV1.minutes,
                )
                .join(
                    SchedulerLessonSliceV1,
                    SchedulerLessonSliceV1.lesson_id == SchedulerLessonV1.id,
                )
                .where(
                    SchedulerLessonV1.organization_id == org,
                    SchedulerLessonV1.version_id == version_id,
                    SchedulerLessonSliceV1.organization_id == org,
                )
            )
        ).all():
            if lesson_id not in missed:
                placed[(assignments[assignment_id].class_id, module_id)] += minutes
            lesson_teachers.add(teacher_id)
        unplaced: dict[tuple[int, int], int] = defaultdict(int)
        for row in await db.scalars(
            select(SchedulerVersionUnplacedV1).where(
                SchedulerVersionUnplacedV1.organization_id == org,
                SchedulerVersionUnplacedV1.version_id == version_id,
            )
        ):
            key = (assignments[row.assignment_id].class_id, row.module_id)
            unplaced[key] += row.unplaced_minutes

        demand: dict[tuple[int, int], int] = defaultdict(int)
        # A joint module takes the teacher's time once, for all its classes.
        teacher_units: dict[int, dict[tuple, int]] = defaultdict(dict)
        for row in requirements:
            remaining = row.required_minutes - credited.get((row.assignment_id, row.module_id), 0)
            if remaining <= 0:
                continue
            assignment = assignments[row.assignment_id]
            key = (assignment.class_id, row.module_id)
            demand[key] += remaining
            unit = (joint.get(key), row.module_id) if key in joint else key
            units = teacher_units[assignment.teacher_id]
            units[unit] = max(units.get(unit, 0), remaining)

        today = await grid_version_service.school_today(db, org)
        slots: dict[int, dict[str, Any]] = {}
        for building in await db.scalars(
            select(models.SchoolBuilding).where(
                models.SchoolBuilding.organization_id == org,
                models.SchoolBuilding.has_own_grid.is_(True),
            )
        ):
            resolved = await grid_version_service.resolve_grid(
                db, org, today, building_id=building.id
            )
            for block in resolved.blocks:
                slots[block.id] = {
                    "day_of_week": block.day_of_week,
                    "start_time": block.start_time,
                    "end_time": block.end_time,
                }
        marked: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for teacher_id, timeslot_id in (
            await db.execute(
                select(models.Availability.teacher_id, models.Availability.timeslot_id).where(
                    models.Availability.organization_id == org, models.Availability.week == 1
                )
            )
        ).all():
            if timeslot_id in slots:
                marked[teacher_id].append(slots[timeslot_id])
        teachers = [
            {
                "remaining_minutes": sum(teacher_units.get(teacher_id, {}).values()),
                "marked_weekly_minutes": weekly_marked_minutes(
                    marked[teacher_id] if submitted else list(slots.values())
                ),
                "has_lessons": teacher_id in lesson_teachers,
                "active": status == models.MembershipLifecycleStatus.active and can_teach,
            }
            for teacher_id, submitted, status, can_teach in (
                await db.execute(
                    select(
                        models.Teacher.id,
                        models.Teacher.availability_submitted,
                        models.OrganizationMembership.lifecycle_status,
                        models.OrganizationMembership.can_teach,
                    )
                    .join(
                        models.OrganizationMembership,
                        models.OrganizationMembership.id
                        == models.Teacher.organization_membership_id,
                    )
                    .where(models.Teacher.organization_id == org)
                )
            ).all()
        ]
        blocked, _class_blocked = await _load_blocked_dates(db, org, year.start_date.year)
        end = year.hard_end_date if to_hard_end else year.preferred_end_date
    return hours_balance(
        demand=demand,
        placed=placed,
        unplaced=unplaced,
        teachers=teachers,
        weeks=school_weeks(start, end, blocked),
        together={
            (assignments[row.assignment_id].class_id, row.module_id): row.assignment_id
            for row in requirements
            if row.assignment_id in given_out_again
        },
    )


async def _run_phase_3_checks(
    loaded: Any,
    config: argparse.Namespace,
    metrics: dict[str, Any],
    timings: dict[str, float],
    memory: dict[str, float],
    progress: dict[str, str],
    *,
    hooks: Phase3Hooks | None = None,
) -> dict[str, Any]:
    import scripts.school_acceptance as core

    phase_started = perf_counter()

    progress["step"] = "parse_phase_3_config"
    folhas = loaded.cfg.get(_TRAVEL_SETTINGS_KEY)
    core._require(
        isinstance(folhas, Mapping),
        "Configuracao_operacional.json is missing folhas_operacionais.",
    )
    building_plan = plan_buildings(loaded.cfg.get("turmas") or [], loaded.cfg.get("salas") or [])
    grids = parse_grid_sheet(folhas.get(_GRID_SHEET) or [])
    transport = parse_transport_settings(folhas.get(_TRAVEL_SHEET) or [])
    day_plans = plan_class_building_days(folhas.get(_CLASS_DAYS_SHEET) or [], building_plan)
    metrics["buildings"] = {
        "first_building_code": building_plan.first_code,
        "building_codes": list(building_plan.codes),
        "new_building_codes": list(building_plan.new_codes),
        "class_counts_by_location": dict(building_plan.class_counts_by_location),
        "rooms_kept_in_first_building": building_plan.rooms_kept_in_first_building,
        "travel_minutes": transport.travel_minutes,
        "lunch_min_duration_minutes": transport.lunch_min_duration_minutes,
    }
    metrics["class_building_days_planned"] = len(day_plans)

    lunch_expected = transport.lunch_min_duration_minutes is not None

    progress["step"] = "set_generation_dates"
    metrics["generation_dates"] = await core._set_generation_dates(loaded, config)
    generation_start = date.fromisoformat(metrics["generation_dates"]["generation_start"])

    progress["step"] = "configure_buildings"
    building_ids, building_metrics = await _configure_buildings(
        loaded, building_plan, grids, transport
    )
    metrics["buildings"].update(building_metrics)

    progress["step"] = "move_classes_and_rooms"
    metrics["buildings"].update(await _move_classes_and_rooms(loaded, building_plan, building_ids))

    progress["step"] = "create_class_building_days"
    metrics["class_building_days_created"] = await _create_class_building_days(
        loaded, day_plans, building_ids
    )

    progress["step"] = "retype_sala_rooms_to_normal"
    metrics["rooms_retyped_to_normal"] = await core._retype_sala_rooms_to_normal(loaded)

    progress["step"] = "give_normal_rooms"
    metrics["rooms_given_normal_type"] = await _give_normal_rooms_to_buildings(loaded, building_ids)

    progress["step"] = "import_availability_proposals"
    proposal_metrics = await _import_proposals(loaded)
    metrics["proposal_import"] = proposal_metrics

    progress["step"] = "prove_imported_marks"
    marks_proof = await _prove_imported_marks(loaded)
    metrics["imported_marks"] = marks_proof
    core._require(
        marks_proof["differences"] == 0 and marks_proof["explicit"]["workbook"] > 0,
        f"Stored marks differ from the workbook: {marks_proof}",
    )

    progress["step"] = "create_protected_role_and_meeting"
    role_metrics = await _create_protected_role_and_meeting(
        loaded, generation_start=generation_start
    )
    metrics["protected_role"] = role_metrics["protected_role"]
    metrics["meeting"] = role_metrics["meeting"]

    if hooks is not None and hooks.after_setup is not None:
        progress["step"] = "phase_4_setup"
        setup_metrics = await hooks.after_setup(loaded)
        if setup_metrics is not None:
            metrics["phase_4_setup"] = setup_metrics

    progress["step"] = "w01_metrics"
    metrics["w01"] = await _w01_metrics(loaded)

    progress["step"] = "preflight_report"
    preflight = await _preflight_metrics(loaded)
    metrics["preflight"] = preflight
    core._require(
        not preflight["blocking"],
        f"Preflight is blocking: {preflight['issues_by_code']}",
    )

    progress["step"] = "round_1_generation"
    round_1_job = await _generate_via_api(loaded, idempotency_key="phase3-round-1")
    timings["generation_round_1_s"] = round_1_job["seconds"]
    memory["round_1_peak_before_mib"] = round_1_job["peak_before_mib"]
    memory["round_1_peak_after_mib"] = round_1_job["peak_after_mib"]
    progress["step"] = "round_1_proposal_metrics"
    round_1_metrics = await core._proposal_metrics(loaded, version_id=round_1_job["version_id"])
    round_1_metrics.update(
        {
            "status": round_1_job["status"],
            "result_code": round_1_job["result_code"],
            "strategy": round_1_job["strategy"],
        }
    )
    metrics["round_1"] = round_1_metrics

    progress["step"] = "round_1_approval"
    approval_1 = await core._approve_proposal(loaded, round_1_job["proposal_id"])
    timings["approval_round_1_s"] = approval_1["seconds"]
    active_version_id = approval_1["active_version_id"]

    progress["step"] = "round_1_violations"
    round_1_violations, final_trip_samples, round_1_records = await _check_version(
        loaded,
        version_id=active_version_id,
        skip_blank_mark=hooks.skip_blank_mark if hooks is not None else None,
    )
    round_1_metrics["violations"] = round_1_violations
    if hooks is not None and hooks.after_version is not None:
        progress["step"] = "phase_4_round_1"
        metrics["phase_4_round_1"] = await hooks.after_version(
            loaded, active_version_id, round_1_records
        )
    progress["step"] = "round_1_hours_balance"
    round_1_metrics["hours_balance"] = await _hours_report(
        loaded,
        version_id=active_version_id,
        start=generation_start,
        to_hard_end=False,
        given_out_again=(
            hooks.given_out_again() if hooks is not None and hooks.given_out_again else ()
        ),
    )
    _require_hours("Round 1", round_1_metrics["hours_balance"])
    final_violations = round_1_violations
    _require_proof("Round 1", round_1_violations, lunch=lunch_expected)

    progress["step"] = "round_2_eligibility"
    unplaced_class_ids = await core._unplaced_class_ids(loaded, version_id=active_version_id)
    metrics["round_2_authorized_classes"] = len(unplaced_class_ids)
    if unplaced_class_ids:
        progress["step"] = "round_2_authorization"
        await core._authorize_classes(loaded, unplaced_class_ids)
        progress["step"] = "preflight_round_2"
        preflight_2 = await _preflight_metrics(loaded)
        metrics["preflight_round_2"] = preflight_2
        core._require(
            not preflight_2["blocking"],
            f"Preflight is blocking before round 2: {preflight_2['issues_by_code']}",
        )
        progress["step"] = "round_2_generation"
        round_2_job = await _generate_via_api(loaded, idempotency_key="phase3-round-2")
        timings["generation_round_2_s"] = round_2_job["seconds"]
        memory["round_2_peak_before_mib"] = round_2_job["peak_before_mib"]
        memory["round_2_peak_after_mib"] = round_2_job["peak_after_mib"]
        progress["step"] = "round_2_proposal_metrics"
        round_2_metrics = await core._proposal_metrics(loaded, version_id=round_2_job["version_id"])
        round_2_metrics.update(
            {
                "status": round_2_job["status"],
                "result_code": round_2_job["result_code"],
                "strategy": round_2_job["strategy"],
                "authorized_class_ids": unplaced_class_ids,
            }
        )
        progress["step"] = "round_2_approval"
        approval_2 = await core._approve_proposal(loaded, round_2_job["proposal_id"])
        timings["approval_round_2_s"] = approval_2["seconds"]
        active_version_id = approval_2["active_version_id"]
        metrics["round_2"] = round_2_metrics
        progress["step"] = "round_2_violations"
        round_2_violations, final_trip_samples, round_2_records = await _check_version(
            loaded,
            version_id=active_version_id,
            skip_blank_mark=hooks.skip_blank_mark if hooks is not None else None,
        )
        round_2_metrics["violations"] = round_2_violations
        if hooks is not None and hooks.after_version is not None:
            progress["step"] = "phase_4_round_2"
            metrics["phase_4_round_2"] = await hooks.after_version(
                loaded, active_version_id, round_2_records
            )
        progress["step"] = "round_2_hours_balance"
        round_2_metrics["hours_balance"] = await _hours_report(
            loaded,
            version_id=active_version_id,
            start=generation_start,
            to_hard_end=True,
            replanned=True,
        )
        _require_hours("Round 2", round_2_metrics["hours_balance"])
        final_violations = round_2_violations
        _require_proof("Round 2", round_2_violations, lunch=lunch_expected)
    else:
        metrics["round_2"] = {"skipped": "no_unplaced_classes"}
    metrics["final_version_id"] = active_version_id
    progress["step"] = "final_version_proof"
    _require_proof(
        "Final version",
        final_violations,
        two_buildings=len(building_plan.codes) > 1,
        lunch=lunch_expected,
    )

    progress["step"] = "scheduled_lesson_teacher_check"
    teacher_check = await core._lesson_teacher_check(loaded, version_id=active_version_id)
    core._require(
        teacher_check["mismatch_count"] == 0,
        "Scheduled lessons assigned to a teacher of another module: "
        f"{teacher_check['mismatches'][:5]}",
    )
    metrics["scheduled_lessons_checked"] = teacher_check["checked"]
    metrics["scheduled_teacher_mismatches"] = teacher_check["mismatch_count"]
    metrics["trip_samples"] = final_trip_samples

    progress["step"] = "complete"
    memory["process_peak_mib"] = core.peak_memory_mib()
    timings["phase_3_total_s"] = perf_counter() - phase_started
    return {
        "phase": config.phase,
        "metrics": metrics,
        "timings_s": timings,
        "memory_mib": memory,
    }


async def run_phase_3(config: argparse.Namespace) -> dict[str, Any]:
    """Run Phase 3 buildings, availability and roles acceptance checks."""
    import scripts.school_acceptance as core

    return await core._run_acceptance_phase(
        config,
        label="P3",
        prefix="p3",
        checks_step="phase_3_checks",
        checks=_run_phase_3_checks,
    )
