"""Phase 5 local school acceptance (S14): a week in the office of the school.

It runs phase 4 and, on the first published timetable, records a week of absence and moves,
creates and removes lessons through the API. The checks of phases 3 and 4 then read the
database again, without the code that judged the edits.
"""

from __future__ import annotations

import random
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from itertools import combinations
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Any

from scripts import school_acceptance as core
from scripts import school_acceptance_phase3 as p3
from scripts import school_acceptance_phase4_run as p4run

MOVES, CREATIONS, REMOVALS = 10, 3, 3
EMPTY_HOURS = 40
SMALL_ABSENCE = 11
# Seconds of the slowest answer: F5-R24 for the absences, F5-R22 and the WBS for the edits.
LIMITS = {"absence": 8.0, "small_absence": 3.0, "places": 2.0, "edit": 3.0}
EDITS = "/lesson-edits"
INTERNSHIPS = 2
PLAN_IS_BEHIND = frozenset(
    {"MODULE_MISMATCH", "COVERAGE_MISMATCH", "CONCENTRATION_ORDER", "CLASS_HOUR_LIMIT"}
)
OUTSIDE = "OUT_OF_CALENDAR"
GROUP_HOURS = "GROUP_DAY_HOURS"


@dataclass
class DayToDay:
    """What the edits did, for the proof after the next generation."""

    removed: dict[int, int] = field(default_factory=dict)
    removed_class: dict[int, int] = field(default_factory=dict)
    internships: dict[int, date] = field(default_factory=dict)
    seconds: dict[str, list[float]] = field(default_factory=dict)
    refusals: Counter[str] = field(default_factory=Counter)
    absences: list[tuple[int, date]] = field(default_factory=list)
    given_out_again: set[int] = field(default_factory=set)


@dataclass(frozen=True)
class Taken:
    """One hour that a teacher, a class and a room really spend."""

    key: str
    day: date
    start: time
    end: time
    teacher_id: int
    class_id: int | None
    room_id: int | None


def clashes(rows: Iterable[Taken], shared_rooms: Set[int]) -> list[tuple[str, int, date, str, str]]:
    """Two different uses of one teacher, class or room at the same time (F5-I02)."""
    uses: dict[tuple[str, int, date], set[tuple[time, time, str]]] = defaultdict(set)
    for row in rows:
        room_id = None if row.room_id in shared_rooms else row.room_id
        for kind, owner in (
            ("teacher", row.teacher_id),
            ("class", row.class_id),
            ("room", room_id),
        ):
            if owner is not None:
                uses[(kind, owner, row.day)].add((row.start, row.end, row.key))
    return [
        (*about, first[2], second[2])
        for about, hours in sorted(uses.items())
        for first, second in combinations(sorted(hours), 2)
        if first[2] != second[2] and second[0] < first[1]
    ]


@dataclass(frozen=True)
class Complaint:
    """One violation of the published timetable, with what it is about."""

    code: str
    unit: int | None
    resource: tuple[str | None, int | None]
    day: date | None
    teacher_id: int | None
    detail: str = ""


def added(before: Iterable[Complaint], after: Iterable[Complaint]) -> dict[Any, int]:
    """Complaints that the edits brought: one that leaves does not hide a new one."""

    def about(rows: Iterable[Complaint]) -> Counter[Any]:
        return Counter((row.code, row.unit, row.resource) for row in rows)

    return dict(about(after) - about(before))


@dataclass(frozen=True)
class Piece:
    """Minutes of one module that one lesson gives."""

    at: Any
    module_id: int
    offset: int
    minutes: int
    lost: bool


def goes_on_without_the_lost(
    pieces: Iterable[Piece],
    modules: Sequence[tuple[int, int]],
    executed: Mapping[int, int],
    unplaced: int,
) -> bool:
    """The lessons given follow the modules without a jump, and every minute has an owner.

    An edit gives the modules out again. A lost lesson gives nothing, and its minutes are a
    debt until the next generation, so the timetable alone looks short of them.
    """
    rows = sorted(pieces, key=lambda row: (row.at, row.offset))
    lost = sum(row.minutes for row in rows if row.lost)
    flow = [
        (module_id, minute)
        for module_id, required in modules
        for minute in range(executed.get(module_id, 0), required)
    ]
    given = [
        (row.module_id, minute)
        for row in rows
        if not row.lost
        for minute in range(row.offset, row.offset + row.minutes)
    ]
    whole = len(given) + lost + unplaced == len(flow)
    return lost > 0 and whole and given == flow[: len(given)]


def not_from_the_absence(
    complaints: Iterable[Complaint], teacher_id: int, monday: date
) -> list[Complaint]:
    """Complaints that the lost lessons of one week of absence do not explain.

    A lost lesson meets its own absence, in its teacher, class and room. The hours of the
    unit no longer match the plan until the next generation, and its class counts the lost
    lesson and the substitution. The absence leaves no room for the hours of a role that
    week. A substitute over another lesson is not explained.
    """
    year, number, _day = monday.isocalendar()
    week = range(monday.toordinal(), monday.toordinal() + 7)
    return [
        row
        for row in complaints
        if row.code not in PLAN_IS_BEHIND
        and not (
            row.code == "RESOURCE_UNAVAILABLE"
            and row.teacher_id == teacher_id
            and row.day is not None
            and row.day.toordinal() in week
        )
        and not (
            row.code == "ROLE_CAPACITY"
            and row.resource == ("teacher", teacher_id)
            and f"ISO week {year}-W{number:02d}," in row.detail
        )
    ]


def possible(places: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [row for row in places if not row["reasons"]]


def full_week_of(lessons: Sequence[Mapping[str, Any]], after: date) -> date:
    """The Monday of the first whole week of lessons after ``after``."""
    days: dict[date, set[date]] = {}
    for row in lessons:
        day = row["school_date"]
        if day > after:
            days.setdefault(day - timedelta(days=day.weekday()), set()).add(day)
    whole = sorted(monday for monday, dates in days.items() if len(dates) >= 5)
    core._require(bool(whole), "No whole week of lessons after the start.")
    return whole[0]


def busiest_teacher(
    lessons: Sequence[Mapping[str, Any]], monday: date, at_most: int | None = None
) -> int:
    """The teacher with the most lessons that week: the hardest absence of that size."""
    count = Counter(
        row["teacher_id"]
        for row in lessons
        if monday <= row["school_date"] < monday + timedelta(days=7)
    )
    if at_most is not None:
        count = Counter({teacher: n for teacher, n in count.items() if n <= at_most})
    core._require(bool(count), "Nobody teaches in the chosen week.")
    return min(count, key=lambda teacher: (-count[teacher], teacher))


def over_limit(seconds: Mapping[str, Sequence[float]]) -> dict[str, float]:
    """The slowest run of each action that passed its limit."""
    return {
        name: round(max(values), 2)
        for name, values in seconds.items()
        if values and max(values) > LIMITS.get(name, float("inf"))
    }


def not_placed_again(removed: Mapping[int, int], unplaced: Mapping[int, int]) -> dict[int, int]:
    """Units with more minutes to place than before their lesson was removed."""
    return {
        unit: unplaced.get(unit, 0) - before
        for unit, before in removed.items()
        if unplaced.get(unit, 0) > before
    }


def with_hours_of(every: Mapping[str, Any], given: Mapping[str, Any]) -> dict[str, Any]:
    """The rules over every lesson, with the hours of the classes over the lessons given.

    A lesson that its teacher missed and nobody replaced leaves the class free at that hour.
    """
    difference = given["class_hours"]["violations"] - every["class_hours"]["violations"]
    return {
        **every,
        "class_hours": given["class_hours"],
        "violations_total": every["violations_total"] + difference,
    }


def _shown(lesson: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "lesson_id": lesson["lesson_id"],
        "shown_starts_at": lesson["starts_at"],
        "shown_room_id": lesson["room_id"],
    }


class _Office:
    """The API as the direction uses it, with the time of each answer."""

    def __init__(self, client: Any, api: str, state: DayToDay) -> None:
        self.client, self.api, self.state = client, api, state

    def refused(self, response: Any) -> bool:
        """A refusal is an answer, and the report says how many there were of each kind."""
        if response.status_code != 409:
            return False
        detail = response.json().get("detail", {})
        self.state.refusals[detail.get("code") or "unknown"] += 1
        return True

    async def call(self, kind: str, method: str, path: str, **options: Any) -> Any:
        started = perf_counter()
        response = await self.client.request(method, f"{self.api}{path}", **options)
        self.state.seconds.setdefault(kind, []).append(perf_counter() - started)
        return response

    async def places(self, lesson_id: int, monday: date) -> Any:
        return await self.call(
            "places",
            "GET",
            f"{EDITS}/places",
            params={"lesson_id": lesson_id, "week_start": monday.isoformat()},
        )


async def _lessons_without_teacher(loaded: Any, version_id: int) -> frozenset[int]:
    """Lessons with a recorded absence and no substitute."""
    from sqlalchemy import exists, select

    from app import models
    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure.models import SchedulerLessonLogV1 as Log
    from app.scheduler.infrastructure.models import SchedulerLessonV1 as Lesson

    block = models.OperationalScheduleBlock
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        rows = await db.scalars(
            select(Log.lesson_id)
            .join(Lesson, Lesson.id == Log.lesson_id)
            .where(
                Log.organization_id == loaded.org_id,
                Lesson.organization_id == loaded.org_id,
                Lesson.version_id == version_id,
                Log.status == "OCCURRENCE",
                ~exists().where(
                    block.organization_id == loaded.org_id,
                    block.source_v1_lesson_log_id == Log.id,
                    block.status == models.OperationalBlockStatus.ACTIVE,
                ),
            )
        )
        return frozenset(rows)


async def _unplaced_by_unit(loaded: Any, version_id: int) -> dict[int, int]:
    from sqlalchemy import func, select

    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure.models import SchedulerVersionUnplacedV1 as Unplaced

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        rows = await db.execute(
            select(Unplaced.assignment_id, func.sum(Unplaced.unplaced_minutes))
            .where(Unplaced.organization_id == loaded.org_id, Unplaced.version_id == version_id)
            .group_by(Unplaced.assignment_id)
        )
        return {int(unit): int(minutes) for unit, minutes in rows}


def away(row: Taken, absences: Iterable[tuple[int, date]]) -> bool:
    """The teacher is absent that week."""
    return any(
        row.teacher_id == teacher and monday <= row.day < monday + timedelta(days=7)
        for teacher, monday in absences
    )


async def _bundle_of(db: Any, loaded: Any, version_id: int) -> tuple[Any, Any]:
    """A published version and what the next generation would read."""
    from app.scheduler.domain.candidate import SchedulingStrategy
    from app.scheduler.infrastructure.group_lessons import load_group_lessons
    from app.scheduler.infrastructure.models import SchedulerVersionV1
    from app.scheduler.infrastructure.snapshot import load_snapshot

    version = await db.get(SchedulerVersionV1, version_id)
    year_id = version.school_year_id
    bundle = await load_snapshot(
        db,
        loaded.org_id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=datetime.now(UTC),
        school_year_id=year_id,
        group_lessons=await load_group_lessons(
            db, loaded.org_id, year_id, version_id, "Europe/Lisbon"
        ),
    )
    return version, bundle


@dataclass(frozen=True)
class PlanFacts:
    """What the choices of the rehearsal need to know about the next generation."""

    stable_until: date
    in_a_row: frozenset[int]
    closed: Mapping[int, frozenset[date]]


async def _plan_facts(loaded: Any, version_id: int) -> PlanFacts:
    """The last day where a generation adds nothing, the subjects in a row, the internships."""
    from app.db.tenant import set_async_tenant_context
    from app.scheduler.domain.candidate_validation import concentration_chains

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        _version, bundle = await _bundle_of(db, loaded, version_id)
        await db.rollback()
    core._require(bool(bundle.snapshot.protected_dates), "No day is protected.")
    return PlanFacts(
        stable_until=max(bundle.snapshot.protected_dates),
        in_a_row=frozenset(
            payer
            for chain in concentration_chains(bundle.snapshot)
            for unit in chain
            for payer in bundle.unit_accounting[unit]
        ),
        closed=bundle.snapshot.class_blocked_dates,
    )


async def _hours_in_use(loaded: Any, version_id: int) -> tuple[list[Taken], frozenset[int]]:
    """What really happens in a version, read without the engine, and the shared rooms.

    A missed lesson happens only with its substitute.
    """
    from zoneinfo import ZoneInfo

    from sqlalchemy import and_, func, select

    from app import models
    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure.models import (
        CurricularAssignment,
        SchedulerGroupLessonV1,
        SchedulerLessonLogV1,
        SchedulerLessonV1,
    )
    from app.scheduler.infrastructure.snapshot import load_shared_room_ids

    zone, org = ZoneInfo("Europe/Lisbon"), loaded.org_id
    block, lesson, log = models.OperationalScheduleBlock, SchedulerLessonV1, SchedulerLessonLogV1
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, org)
        lessons = (
            await db.execute(
                select(lesson, CurricularAssignment.class_id, log.status, block)
                .join(
                    CurricularAssignment,
                    and_(
                        CurricularAssignment.id == lesson.assignment_id,
                        CurricularAssignment.organization_id == org,
                    ),
                )
                .outerjoin(log, and_(log.lesson_id == lesson.id, log.organization_id == org))
                .outerjoin(
                    block,
                    and_(
                        block.source_v1_lesson_log_id == log.id,
                        block.organization_id == org,
                        block.status == models.OperationalBlockStatus.ACTIVE,
                    ),
                )
                .where(lesson.organization_id == org, lesson.version_id == version_id)
            )
        ).all()
        groups = (
            await db.scalars(
                select(SchedulerGroupLessonV1).where(
                    SchedulerGroupLessonV1.organization_id == org,
                    SchedulerGroupLessonV1.version_id == version_id,
                )
            )
        ).all()
        shared = await load_shared_room_ids(db, org)
        planned = await db.scalar(
            select(func.count()).where(
                block.organization_id == org, block.status == models.OperationalBlockStatus.ACTIVE
            )
        )
    found = sum(replacement is not None for *_lesson, replacement in lessons)
    core._require(
        found == planned, f"{planned} substitutions are planned and the version has {found}."
    )

    def taken(key: str, row: Any, teacher: int, class_id: int | None, room: int | None) -> Taken:
        start, end = row.starts_at.astimezone(zone), row.ends_at.astimezone(zone)
        return Taken(key, start.date(), start.time(), end.time(), teacher, class_id, room)

    rows = []
    for row, class_id, status, replacement in lessons:
        if status != "OCCURRENCE":
            rows.append(taken(row.stable_key, row, row.teacher_id, class_id, row.room_id))
        elif replacement is not None:
            teacher, room = replacement.teacher_id, replacement.room_id
            rows.append(taken(f"{row.stable_key} substitute", row, teacher, class_id, room))
    # The students of a group are only part of a class: the hour is not of the whole class.
    group_hours = [
        taken(f"group {row.stable_key}", row, row.teacher_id, None, row.room_id) for row in groups
    ]
    return [*rows, *group_hours], shared


async def _require_no_clash(label: str, loaded: Any, version_id: int, state: DayToDay) -> int:
    """No resource twice at one hour, and nothing for a teacher in the week of the absence."""
    rows, shared = await _hours_in_use(loaded, version_id)
    found = clashes(rows, shared)
    core._require(not found, f"{label}: {len(found)} clashes: {found[:5]}")
    core._require(bool(state.absences), "No absence was recorded.")
    late = [row for row in rows if away(row, state.absences)]
    core._require(not late, f"{label}: hours of an absent teacher: {late[:5]}")
    return len(rows)


async def _engine_view(loaded: Any, version_id: int) -> list[Complaint]:
    """What a generation says of the whole published timetable."""
    from zoneinfo import ZoneInfo

    from app.db.tenant import set_async_tenant_context
    from app.scheduler.domain.candidate import CandidateSchedule
    from app.scheduler.domain.candidate_validation import validate_candidate
    from app.scheduler.infrastructure import proposals
    from app.scheduler.infrastructure.snapshot import load_version_lessons

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        version, bundle = await _bundle_of(db, loaded, version_id)
        year_id = version.school_year_id
        lessons = await load_version_lessons(
            db,
            loaded.org_id,
            year_id,
            version,
            ZoneInfo(bundle.snapshot.timezone_name),
            **proposals._unit_context(bundle),
        )
        unplaced = await proposals._load_version_unplaced(
            db, loaded.org_id, year_id, version_id, bundle
        )
        report = validate_candidate(
            bundle.snapshot, CandidateSchedule(tuple(lessons.lessons), unplaced=unplaced)
        )
        await db.rollback()
    by_id = {row.lesson_id: row for row in lessons.lessons}
    teacher_of = {row.assignment_id: row.teacher_id for row in bundle.snapshot.assignments}
    return [
        Complaint(
            code=row.code.value,
            unit=row.assignment_id,
            resource=(row.resource_type, row.resource_id),
            day=by_id[row.lesson_id].period.school_date if row.lesson_id in by_id else None,
            teacher_id=teacher_of.get(row.assignment_id),
            detail=row.message,
        )
        for row in report.violations
    ]


async def _full_teachers(loaded: Any, version_id: int) -> set[int]:
    """Teachers with hours that the generation could not place."""
    from sqlalchemy import and_, select

    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure.models import CurricularAssignment, SchedulerVersionUnplacedV1

    left = SchedulerVersionUnplacedV1
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        rows = await db.scalars(
            select(CurricularAssignment.teacher_id)
            .join(
                left,
                and_(
                    left.assignment_id == CurricularAssignment.id,
                    left.organization_id == CurricularAssignment.organization_id,
                ),
            )
            .where(left.organization_id == loaded.org_id, left.version_id == version_id)
        )
        return set(rows)


async def _follow_the_modules(
    loaded: Any, version_id: int, units: Set[int]
) -> dict[int, tuple[int, ...]]:
    """Units whose modules go on without the lessons lost, with the assignment of each class."""
    from sqlalchemy import and_, func, select

    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure.models import (
        SchedulerLessonLogV1,
        SchedulerLessonSliceV1,
        SchedulerLessonV1,
        SchedulerVersionUnplacedV1,
    )

    org, lesson, log = loaded.org_id, SchedulerLessonV1, SchedulerLessonLogV1
    piece, left = SchedulerLessonSliceV1, SchedulerVersionUnplacedV1
    good: dict[int, tuple[int, ...]] = {}
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, org)
        _version, bundle = await _bundle_of(db, loaded, version_id)
        for unit in units:
            # The classes of a joint unit share its modules: one of them tells the story.
            payer = min(bundle.unit_accounting[unit])
            rows = await db.execute(
                select(
                    lesson.starts_at,
                    piece.module_id,
                    piece.offset_minutes,
                    piece.minutes,
                    func.coalesce(log.status == "OCCURRENCE", False),
                )
                .join(piece, and_(piece.lesson_id == lesson.id, piece.organization_id == org))
                .outerjoin(log, and_(log.lesson_id == lesson.id, log.organization_id == org))
                .where(
                    lesson.organization_id == org,
                    lesson.version_id == version_id,
                    lesson.assignment_id == payer,
                )
            )
            unplaced = await db.scalar(
                select(func.coalesce(func.sum(left.unplaced_minutes), 0)).where(
                    left.organization_id == org,
                    left.version_id == version_id,
                    left.assignment_id == payer,
                )
            )
            modules = sorted(bundle.snapshot.assignment_for(unit).modules, key=lambda m: m.sequence)
            if goes_on_without_the_lost(
                [Piece(*row) for row in rows],
                [(row.module_id, row.required_minutes) for row in modules],
                bundle.snapshot.executed_for(unit),
                unplaced,
            ):
                good[unit] = tuple(bundle.unit_accounting[unit])
        await db.rollback()
    return good


async def _absence(
    office: _Office, teacher_id: int, monday: date, kind: str = "absence"
) -> dict[str, Any]:
    """A week of absence with the suggestions accepted: two requests, two clicks."""
    body = {
        "teacher_id": teacher_id,
        "date_from": monday.isoformat(),
        "date_to": (monday + timedelta(days=4)).isoformat(),
        "without_choice": "SUGGESTED",
        "choices": [],
    }
    path = "/occurrences/absence-period"
    shown = await office.call(kind, "POST", f"{path}/preview", json=body)
    p4run._need(shown, 200, "absence preview")
    preview = shown.json()
    body["fingerprint"] = preview["fingerprint"]
    recorded = await office.call(kind, "POST", path, json=body)
    p4run._need(recorded, 200, "absence")
    core._require(preview["pending"] == 0, "The absence left lessons without a decision.")
    office.state.absences.append((teacher_id, monday))
    return {key: preview[key] for key in ("class_days", "substituted", "gaps", "pending", "kept")}


async def _move_lessons(
    office: _Office, lessons: Sequence[Mapping[str, Any]], monday: date, rng: random.Random
) -> dict[str, Any]:
    moved, reasons, locks = 0, Counter(), Counter()
    for row in lessons:
        if moved == MOVES:
            break
        response = await office.places(row["lesson_id"], monday)
        p4run._need(response, 200, "places")
        answer = response.json()
        reasons.update(place["reasons"][0] for place in answer["places"] if place["reasons"])
        if answer["lock"]:
            locks[answer["lock"]] += 1
            continue
        # Too many hours for the students of a group is only a notice: the direction decides.
        targets = [
            place for place in possible(answer["places"]) if GROUP_HOURS not in place["notices"]
        ]
        if not targets:
            continue
        target = rng.choice(targets)
        place = {key: target[key] for key in ("date", "start_time", "end_time", "room_id")}
        body = {**_shown(answer["lesson"]), **place}
        result = await office.call("edit", "POST", f"{EDITS}/move", json=body)
        p4run._need(result, 200, "move")
        moved += 1
    core._require(moved == MOVES, f"Only {moved} of {MOVES} lessons could move.")
    return {"moved": moved, "first_reasons": dict(reasons), "locks": dict(locks)}


async def _remove_lessons(
    office: _Office,
    lessons: Sequence[Mapping[str, Any]],
    monday: date,
    unplaced: Mapping[int, int],
    in_a_row: Set[int],
    full_teachers: Set[int],
    state: DayToDay,
) -> list[dict[str, Any]]:
    """Remove lessons of different units and keep the hour that each one leaves empty.

    Two kinds of lesson have no promise of another hour, and the handover of the phase names
    them. A subject in a row: its only legal hour can be the one that it leaves, on a day
    where a generation adds nothing. A teacher who already had hours without a place: the
    generation gives their free hours to any of their lessons. Joint lessons stay out too:
    their removal is proven in the tests of the API.
    """
    holes: list[dict[str, Any]] = []
    for row in lessons:
        if len(holes) == REMOVALS:
            break
        unit = int(row["assignment_id"])
        if unit in state.removed or unit in in_a_row or row["teacher_id"] in full_teachers:
            continue
        answer = (await office.places(row["lesson_id"], monday)).json()
        if answer["lock"] or len(answer["lesson"]["class_ids"]) > 1:
            continue
        lesson = answer["lesson"]
        response = await office.call("edit", "POST", f"{EDITS}/remove", json=_shown(lesson))
        if office.refused(response):
            continue
        p4run._need(response, 200, "remove")
        state.removed[unit] = unplaced.get(unit, 0)
        state.removed_class[unit] = row["class_id"]
        holes.append(lesson)
    core._require(len(holes) == REMOVALS, f"Only {len(holes)} of {REMOVALS} could be removed.")
    return holes


async def _offered(
    office: _Office, class_id: int, slot: Mapping[str, str]
) -> list[Mapping[str, Any]]:
    response = await office.call(
        "places", "GET", f"{EDITS}/offers", params={"class_id": class_id, **slot}
    )
    if office.refused(response):
        return []
    p4run._need(response, 200, "offers")
    return possible(response.json())


async def _create(office: _Office, offer: Mapping[str, Any], slot: Mapping[str, str]) -> None:
    body = {"assignment_id": offer["assignment_id"], "room_id": offer["room_id"], **slot}
    p4run._need(await office.call("edit", "POST", f"{EDITS}/create", json=body), 201, "create")


def empty_hours(lessons: Sequence[Mapping[str, Any]]) -> list[tuple[int, dict[str, str]]]:
    """Hours without a lesson on the days that each class has lessons."""
    hours = sorted({(row["start_time"], row["end_time"]) for row in lessons})
    busy = {(row["class_id"], row["school_date"], row["start_time"]) for row in lessons}
    days = sorted({(row["school_date"], row["class_id"]) for row in lessons})
    return [
        (class_id, _slot(day, start, end))
        for day, class_id in days
        for start, end in hours
        if (class_id, day, start) not in busy
    ]


def _slot(day: date, start: Any, end: Any) -> dict[str, str]:
    return {
        "date": day.isoformat(),
        "start_time": start.isoformat(),
        "end_time": end.isoformat(),
    }


async def _create_lessons(
    office: _Office,
    lessons: Sequence[Mapping[str, Any]],
    monday: date,
    rng: random.Random,
    state: DayToDay,
) -> dict[str, int]:
    """Give empty hours to subjects with hours left.

    The generation already used almost every empty hour that has a teacher. After some
    of them, the direction exchanges a lesson: it removes one and creates it again.
    """
    empty = rng.sample(empty_hours(lessons), EMPTY_HOURS)
    filled = 0
    for class_id, slot in empty:
        offers = await _offered(office, class_id, slot)
        offers = [row for row in offers if row["assignment_id"] not in state.removed]
        if offers and filled < CREATIONS:
            await _create(office, offers[0], slot)
            filled += 1
    exchanged = 0
    for row in lessons:
        if filled + exchanged == CREATIONS:
            break
        unit = row["assignment_id"]
        answer = (await office.places(row["lesson_id"], monday)).json()
        if unit in state.removed or answer["lock"] or len(answer["lesson"]["class_ids"]) > 1:
            continue
        removed = await office.call(
            "edit", "POST", f"{EDITS}/remove", json=_shown(answer["lesson"])
        )
        if office.refused(removed):
            continue
        p4run._need(removed, 200, "remove")
        slot = _slot(row["school_date"], row["start_time"], row["end_time"])
        offers = await _offered(office, row["class_id"], slot)
        same = [offer for offer in offers if offer["assignment_id"] == unit]
        core._require(bool(same), "The hour of a removed lesson does not take it back.")
        await _create(office, same[0], slot)
        exchanged += 1
    core._require(filled + exchanged == CREATIONS, "The lessons could not be created.")
    return {"in_empty_hours": filled, "exchanged": exchanged, "empty_hours_tried": len(empty)}


def free_school_days(
    lessons: Sequence[Mapping[str, Any]], week: Sequence[Mapping[str, Any]], after: date
) -> list[tuple[int, date]]:
    """School days after a date, empty for a class that has lessons in ``week``."""
    days = sorted({row["school_date"] for row in lessons if row["school_date"] > after})
    busy = {(row["class_id"], row["school_date"]) for row in lessons}
    classes = sorted({row["class_id"] for row in week})
    return [(class_id, day) for class_id in classes for day in days if (class_id, day) not in busy]


async def _internship_refused(
    loaded: Any,
    office: _Office,
    everyone: Sequence[Mapping[str, Any]],
    week: Sequence[Mapping[str, Any]],
    after: date,
    state: DayToDay,
) -> dict[str, int]:
    """Rehearsal 2 of HO-03: nothing can go to a day of internship.

    The files of the school have no internship, so the direction marks one, on a day
    after ``after`` that is empty for the class: no lesson is lost. The class has a subject with hours
    to place, so only the internship can refuse the creation. The internships stay for
    the next generation.
    """
    free = free_school_days(everyone, week, after)
    for unit, class_id in state.removed_class.items():
        if len(state.internships) == INTERNSHIPS:
            break
        day = next((day for owner, day in free if owner == class_id), None)
        if day is None or class_id in state.internships:
            continue
        for row in (row for row in week if row["class_id"] == class_id):
            before = await _reasons_on(office, row, day)
            if before is not None:
                break
        else:
            continue
        core._require(
            all(OUTSIDE not in reasons for reasons in before),
            "The day was closed before the internship.",
        )
        body = {"name": "Estágio do ensaio", "event_type": "internship_flow"}
        body |= {"start_date": day.isoformat(), "end_date": day.isoformat()}
        body |= {"class_ids": [class_id]}
        event = await office.call("setup", "POST", "/school/calendar-events/", json=body)
        p4run._need(event, 200, "internship")
        await _in_the_generated_year(loaded, event.json()["id"])
        after = await _reasons_on(office, row, day)
        core._require(
            after is not None and all(OUTSIDE in reasons for reasons in after),
            "A lesson could move to a day of internship.",
        )
        await _create_and_move_refused(office, row, day, unit)
        state.internships[class_id] = day
    tried = len(state.internships)
    core._require(tried == INTERNSHIPS, f"Only {tried} internships were tried.")
    return {"classes_tried": tried}


async def _in_the_generated_year(loaded: Any, event_id: int) -> None:
    """The acceptance starts the generated year in January and leaves the school settings.

    The app keeps the two dates equal, and an event belongs to the year of the settings.
    """
    from sqlalchemy import select, update

    from app import models
    from app.db.tenant import set_async_tenant_context

    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        start = await db.scalar(
            select(models.SchedulerSchoolYear.start_date).where(
                models.SchedulerSchoolYear.organization_id == loaded.org_id,
                models.SchedulerSchoolYear.is_active,
            )
        )
        await db.execute(
            update(models.SchoolCalendarEvent)
            .where(
                models.SchoolCalendarEvent.organization_id == loaded.org_id,
                models.SchoolCalendarEvent.id == event_id,
            )
            .values(school_year_start_year=start.year)
        )
        await db.commit()


async def _reasons_on(office: _Office, row: Mapping[str, Any], day: date) -> list[list[str]] | None:
    """Why the lesson cannot go to each hour of one day; nothing for a locked lesson."""
    answer = await office.places(row["lesson_id"], day - timedelta(days=day.weekday()))
    p4run._need(answer, 200, "places of an internship week")
    if answer.json()["lock"]:
        return None
    return [
        place["reasons"] for place in answer.json()["places"] if place["date"] == day.isoformat()
    ] or None


async def _create_and_move_refused(
    office: _Office, row: Mapping[str, Any], day: date, unit: int
) -> None:
    monday = day - timedelta(days=day.weekday())
    lesson = (await office.places(row["lesson_id"], monday)).json()["lesson"]
    slot = _slot(day, row["start_time"], row["end_time"])
    move = {**_shown(lesson), **slot, "room_id": lesson["room_id"]}
    create = {"assignment_id": unit, "room_id": lesson["room_id"], **slot}
    for path, body in (("move", move), ("create", create)):
        answer = await office.call("edit", "POST", f"{EDITS}/{path}", json=body)
        reasons = answer.json().get("detail", {}).get("context", {}).get("reasons", ())
        core._require(
            answer.status_code == 409 and OUTSIDE in reasons,
            f"The internship did not refuse to {path}: {answer.status_code} {reasons}",
        )


async def day_to_day(
    loaded: Any, version_id: int, records: Sequence[Mapping[str, Any]], state: DayToDay
) -> dict[str, Any]:
    """The week of the direction on one published version."""
    rng = random.Random(5)
    lessons = await _lessons_of(loaded, version_id)
    monday = full_week_of(lessons, min(row["school_date"] for row in lessons))
    absence_week = monday + timedelta(days=14)
    unplaced = await _unplaced_by_unit(loaded, version_id)
    published = await _engine_view(loaded, version_id)
    core._require(not published, f"The published timetable breaks rules: {published[:5]}")
    facts = await _plan_facts(loaded, version_id)
    week = [row for row in lessons if monday <= row["school_date"] < monday + timedelta(days=7)]
    rng.shuffle(week)
    async with p4run._api_client(loaded) as (client, api):
        office = _Office(client, api, state)
        teacher = busiest_teacher(lessons, absence_week)
        report: dict[str, Any] = {"absence": await _absence(office, teacher, absence_week)}
        small_week = absence_week + timedelta(days=7)
        small = busiest_teacher(lessons, small_week, at_most=SMALL_ABSENCE)
        report["small_absence"] = await _absence(office, small, small_week, "small_absence")
        # The lost lessons stay in the published timetable until the next generation, so the
        # engine complains of them. Only what the edits add counts.
        before = await _engine_view(loaded, version_id)
        strange = before
        for who, when in state.absences:
            strange = not_from_the_absence(strange, who, when)
        core._require(not strange, f"The absence broke the timetable: {strange[:5]}")
        report["moves"] = await _move_lessons(office, week, monday, rng)
        week = await _lessons_of(loaded, version_id, monday)
        rng.shuffle(week)
        report["removed"] = len(
            await _remove_lessons(
                office,
                week,
                monday,
                unplaced,
                facts.in_a_row,
                await _full_teachers(loaded, version_id),
                state,
            )
        )
        week = await _lessons_of(loaded, version_id, monday)
        rng.shuffle(week)
        report["created"] = await _create_lessons(office, week, monday, rng, state)
        week = await _lessons_of(loaded, version_id, monday)
        report["internship"] = await _internship_refused(
            loaded, office, lessons, week, facts.stable_until, state
        )
        history = await office.call("places", "GET", EDITS)
        p4run._need(history, 200, "history")
        report["history"] = dict(Counter(row["action"] for row in history.json()))
        core._require(report["history"].get("MOVE") == MOVES, f"History: {report['history']}")
    after = await _engine_view(loaded, version_id)
    report["engine_violations"] = {
        name: dict(Counter(row.code for row in rows))
        for name, rows in (("before", before), ("after", after))
    }
    report["seconds"] = {
        name: {
            "count": len(values),
            "median": round(median(values), 2),
            "max": round(max(values), 2),
        }
        for name, values in state.seconds.items()
    }
    report["records"] = len(records)
    report["refusals"] = dict(state.refusals)
    report["hours_in_use"] = await _require_no_clash("After the edits", loaded, version_id, state)
    new = added(before, after)
    again = {unit for code, unit, _resource in new if code == "MODULE_MISMATCH"}
    explained = await _follow_the_modules(loaded, version_id, again)
    report["modules_given_out_again"] = len(explained)
    state.given_out_again = {row for classes in explained.values() for row in classes}
    new = {
        about: count
        for about, count in new.items()
        if about[0] != "MODULE_MISMATCH" or about[1] not in explained
    }
    core._require(not new, f"The edits by hand broke the timetable: {new}")
    return report


async def _lessons_of(
    loaded: Any, version_id: int, monday: date | None = None
) -> list[dict[str, Any]]:
    """Lessons of a version, one row per class, with local hours."""
    from zoneinfo import ZoneInfo

    from sqlalchemy import select

    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure.models import CurricularAssignment, SchedulerLessonV1

    zone = ZoneInfo("Europe/Lisbon")
    statement = (
        select(
            SchedulerLessonV1.id,
            SchedulerLessonV1.assignment_id,
            SchedulerLessonV1.teacher_id,
            SchedulerLessonV1.school_date,
            SchedulerLessonV1.starts_at,
            SchedulerLessonV1.ends_at,
            CurricularAssignment.class_id,
        )
        .join(
            CurricularAssignment,
            (CurricularAssignment.id == SchedulerLessonV1.assignment_id)
            & (CurricularAssignment.organization_id == SchedulerLessonV1.organization_id),
        )
        .where(
            SchedulerLessonV1.organization_id == loaded.org_id,
            SchedulerLessonV1.version_id == version_id,
        )
        .order_by(SchedulerLessonV1.id)
    )
    if monday is not None:
        statement = statement.where(
            SchedulerLessonV1.school_date >= monday,
            SchedulerLessonV1.school_date < monday + timedelta(days=7),
        )
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        rows = (await db.execute(statement)).all()
    return [
        {
            "lesson_id": row.id,
            "assignment_id": row.assignment_id,
            "teacher_id": row.teacher_id,
            "class_id": row.class_id,
            "school_date": row.school_date,
            "start_time": row.starts_at.astimezone(zone).time(),
            "end_time": row.ends_at.astimezone(zone).time(),
        }
        for row in rows
    ]


def _require_school_rules(label: str, checked: Mapping[str, Any]) -> None:
    """The rules of the school, and W12: no student of a group above the hours of a day."""
    over = checked["class_hours"]["group_day_over"]
    core._require(
        checked["violations_total"] == 0 and over == 0,
        f"{label}: {checked['violations_total']} broken rules, {over} group days too long.",
    )


async def run_phase_5(config: Any) -> dict[str, Any]:
    """Run phase 4 with the week of the direction between its two generations."""
    choices = p4run.load_phase4_choices(Path(config.phase4_choices))
    rules, state = p4run._Phase4State(), DayToDay()
    skip = p4run._skip_blank_mark(rules)

    async def after_version(
        loaded: Any, version_id: int, records: list[dict[str, Any]]
    ) -> dict[str, Any]:
        checked = await p4run.after_version_phase4(loaded, version_id, records, choices=choices)
        if not state.removed:
            checked["day_to_day"] = await day_to_day(loaded, version_id, records, state)
            violations, _trips, edited = await p3._check_version(
                loaded, version_id=version_id, skip_blank_mark=skip
            )
            p3._require_proof("After the edits", violations)
            again = await p4run.after_version_phase4(loaded, version_id, edited, choices=choices)
            checked["after_edits"] = {
                key: again[key]
                for key in ("lessons", "violations_total", "class_hours", "class_gap_hours")
            }
            _require_school_rules("Before the edits", checked)
            _require_school_rules("After the edits", again)
        else:
            missing = not_placed_again(state.removed, await _unplaced_by_unit(loaded, version_id))
            checked["removed_hours_missing"] = missing
            core._require(not missing, f"Removed hours without a place: {missing}")
            checked["hours_in_use"] = await _require_no_clash(
                "After the second generation", loaded, version_id, state
            )
            missed = await _lessons_without_teacher(loaded, version_id)
            core._require(bool(missed), "The second timetable has no lesson without a teacher.")
            held = [row for row in records if row["lesson_id"] not in missed]
            given = await p4run.after_version_phase4(loaded, version_id, held, choices=choices)
            checked = with_hours_of(checked, given)
            _require_school_rules("After the second generation", checked)
            on_internship = [
                row["lesson_id"]
                for row in await _lessons_of(loaded, version_id)
                if state.internships.get(row["class_id"]) == row["school_date"]
            ]
            core._require(not on_internship, f"Lessons in an internship: {on_internship}")
            closed = (await _plan_facts(loaded, version_id)).closed
            core._require(
                all(day in closed.get(who, ()) for who, day in state.internships.items()),
                "The generation did not read an internship.",
            )
        return checked

    report = await core._run_acceptance_phase(
        config,
        label="P5",
        prefix="p5",
        checks_step="phase_5_checks",
        checks=lambda *args: p3._run_phase_3_checks(
            *args,
            hooks=p3.Phase3Hooks(
                after_setup=lambda loaded: p4run.setup_phase4(loaded, choices=choices, state=rules),
                after_version=after_version,
                skip_blank_mark=skip,
                given_out_again=lambda: state.given_out_again,
            ),
        ),
    )
    slow = over_limit(state.seconds)
    core._require(not slow, f"Slower than the limit in seconds: {slow}")
    return report
