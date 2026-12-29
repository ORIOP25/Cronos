"""One published lesson moved, created or removed by hand (F5-D09 to F5-D18).

The active version changes in place. ``HandEditor`` judges both the list of places and
the writing. The history lives in ``scheduler_state_version_events``: each edit is one
event with the lesson before and after, and undoing is a new edit with both swapped.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import BigInteger, cast, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.core.exceptions import AppError
from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import Assignment, ScheduledLesson, SchedulingStrategy
from app.scheduler.domain.capacity import period_in_building
from app.scheduler.domain.manual_edit import HandEditor, Lock, Refusal, Verdict
from app.scheduler.domain.projection import ModuleSlice
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
    SchedulerRecoveryReservationV1,
    SchedulerVersionUnplacedV1,
    SchedulerVersionV1,
)
from app.scheduler.infrastructure.operations import (
    active_year_and_version,
    lock_school_year_state,
)
from app.scheduler.infrastructure.progress import load_open_debt
from app.scheduler.infrastructure.snapshot import (
    SnapshotBundle,
    SnapshotConfigurationError,
    SnapshotScope,
    load_snapshot,
)
from app.services.scheduler_state_service import SchedulerStateService, record_scheduler_change

ENTITY_TYPE = "SCHEDULE_LESSON"
REMOVED_BY_HAND = "REMOVED_BY_HAND"
HISTORY_LIMIT = 50


@dataclass(frozen=True)
class _Desk:
    """The published timetable around one edit, ready to be judged."""

    year: models.SchedulerSchoolYear
    version: SchedulerVersionV1
    bundle: SnapshotBundle
    editor: HandEditor

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.year.timezone)

    def periods_on(self, dates: Collection[date]) -> list[Period]:
        """The grid of ``dates``. The calendar repeats the hours of the other weekdays."""
        return sorted(
            {
                row
                for row in self.bundle.periods
                if row.school_date in dates and self.editor.snapshot.on_grid(row)
            },
            key=lambda row: (row.start_utc, row.building_id or 0),
        )

    def lesson(self, identity: int) -> ScheduledLesson | None:
        return next((row for row in self.editor.lessons if row.lesson_id == identity), None)

    def payers(self, unit_id: int) -> tuple[int, ...]:
        """The assignment of each class that a unit teaches."""
        return tuple(self.bundle.unit_accounting[unit_id])

    def unit_key(self, unit_id: int) -> str:
        return next(key for key, value in self.bundle.unit_keys.items() if value == unit_id)

    def unit_of(self, assignment_id: int) -> Assignment | None:
        return next(
            (
                row
                for row in self.editor.snapshot.assignments
                if assignment_id in self.payers(row.assignment_id)
            ),
            None,
        )

    def period(self, unit: Assignment, day: date, start: time, end: time) -> Period | None:
        """The grid time of the unit's classes at that hour."""
        return next(
            (
                row
                for row in self.periods_on({day})
                if (row.start_local, row.end_local) == (start, end)
                and period_in_building(self.editor.snapshot, unit, row)
            ),
            None,
        )


# ---------------------------------------------------------------------- questions


async def lesson_places(
    db: AsyncSession,
    organization_id: int,
    lesson_id: int,
    *,
    week_start: date,
    now_utc: datetime,
) -> schemas.LessonPlacesRead:
    """Every time of one week for a published lesson, possible or with the reason."""
    year, version = await _active(db, organization_id)
    rows = await _stored_rows(db, organization_id, version, lesson_id)
    desk = await _open(
        db, organization_id, year, version, [rows[0].school_date, week_start], rows, now_utc
    )
    state = (await _describe(db, organization_id, [await _fact(db, organization_id, rows)]))[0]
    lock = await _lock_of(db, organization_id, desk, rows, now_utc)
    places = []
    if lock is None:
        week = _week(week_start)
        lesson = desk.lesson(int(rows[0].stable_key))
        places = desk.editor.places(lesson, desk.periods_on(week))
    names = await _room_names(
        db, organization_id, {row.lesson.room_id for row in places if row.lesson}
    )
    return schemas.LessonPlacesRead(
        lesson=state,
        lock=lock,
        places=[
            schemas.LessonPlaceRead(
                date=row.period.school_date,
                start_time=row.period.start_local,
                end_time=row.period.end_local,
                room_id=row.lesson.room_id if row.lesson else None,
                room_name=names[row.lesson.room_id] if row.lesson else None,
                reasons=list(row.verdict.refusals),
                notices=list(row.verdict.notices),
            )
            for row in sorted(places, key=lambda row: row.period.start_utc)
        ],
    )


@dataclass(frozen=True)
class _Offer:
    unit: Assignment
    payer: int
    lesson: ScheduledLesson | None
    verdict: Verdict
    missing_minutes: int


@dataclass(frozen=True)
class _OfferNames:
    rooms: Mapping[int, str]
    subjects: Mapping[int, str]
    teachers: Mapping[int, str]
    classes: Mapping[int, str]


def _offer_units(desk: _Desk, class_id: int) -> list[tuple[Assignment, int, int]]:
    units = []
    for unit in desk.editor.snapshot.assignments:
        if class_id not in unit.class_ids:
            continue
        missing = desk.editor.missing_minutes(unit.assignment_id)
        if missing <= 0:
            continue
        payer = next(
            row
            for row in desk.payers(unit.assignment_id)
            if desk.bundle.accounting_classes[row] == class_id
        )
        units.append((unit, payer, missing))
    return units


def _offer(
    desk: _Desk,
    unit: Assignment,
    payer: int,
    missing: int,
    period: Period | None,
    outdated: bool,
) -> _Offer:
    if period is None:
        return _Offer(unit, payer, None, Verdict((Refusal.OUT_OF_CALENDAR,)), missing)
    if outdated:
        return _Offer(unit, payer, None, Verdict((Refusal.INVALID,)), missing)
    place = desk.editor.offer(unit.assignment_id, period, _NEW_LESSON)
    return _Offer(unit, payer, place.lesson, place.verdict, missing)


async def _offer_names(
    db: AsyncSession, organization_id: int, offers: Sequence[_Offer]
) -> _OfferNames:
    return _OfferNames(
        rooms=await _room_names(
            db, organization_id, {offer.lesson.room_id for offer in offers if offer.lesson}
        ),
        subjects=await _names(
            db, organization_id, models.Subject, {offer.unit.subject_id for offer in offers}
        ),
        teachers=await _teacher_names(
            db, organization_id, {offer.unit.teacher_id for offer in offers}
        ),
        classes=await _names(
            db,
            organization_id,
            models.Class,
            {class_id for offer in offers for class_id in offer.unit.class_ids},
        ),
    )


def _offer_read(offer: _Offer, names: _OfferNames) -> schemas.LessonOfferRead:
    lesson = offer.lesson
    return schemas.LessonOfferRead(
        assignment_id=offer.payer,
        subject_id=offer.unit.subject_id,
        subject_name=names.subjects[offer.unit.subject_id],
        teacher_name=names.teachers[offer.unit.teacher_id],
        class_names=sorted(names.classes[row] for row in offer.unit.class_ids),
        missing_minutes=offer.missing_minutes,
        credit_minutes=lesson.credit_minutes if lesson else None,
        room_id=lesson.room_id if lesson else None,
        room_name=names.rooms[lesson.room_id] if lesson else None,
        reasons=list(offer.verdict.refusals),
        notices=list(offer.verdict.notices),
    )


def _sorted_offers(offers: Sequence[_Offer], names: _OfferNames) -> list[_Offer]:
    return sorted(
        offers,
        key=lambda offer: (
            bool(offer.verdict.refusals),
            names.subjects[offer.unit.subject_id],
            offer.payer,
        ),
    )


async def class_offers(
    db: AsyncSession,
    organization_id: int,
    *,
    class_id: int,
    day: date,
    start_time: time,
    end_time: time,
    now_utc: datetime,
) -> list[schemas.LessonOfferRead]:
    """The subjects with hours left that a class can have at an empty hour (F5-D13)."""
    year, version = await _active(db, organization_id)
    desk = await _load(
        db,
        organization_id,
        year,
        version,
        SnapshotScope(_week(day), class_ids=frozenset({class_id})),
        now_utc,
    )
    offers = []
    for unit, payer, missing in _offer_units(desk, class_id):
        period = desk.period(unit, day, start_time, end_time)
        outdated = period is not None and await _outdated(
            db, organization_id, desk, unit.assignment_id, now_utc
        )
        offers.append(_offer(desk, unit, payer, missing, period, outdated))
    names = await _offer_names(db, organization_id, offers)
    return [_offer_read(row, names) for row in _sorted_offers(offers, names)]


def _class_periods(desk: _Desk, class_id: int, week: frozenset[date]) -> list[Period]:
    snapshot = desk.editor.snapshot
    periods: dict[tuple[date, time, time], Period] = {}
    for period in desk.periods_on(week):
        grid_building = snapshot.grid_building_for_class_on(class_id, period.school_date)
        if period.building_id not in (None, grid_building):
            continue
        periods.setdefault((period.school_date, period.start_local, period.end_local), period)
    return sorted(
        periods.values(),
        key=lambda row: (row.school_date, row.start_local, row.end_local),
    )


def _busy_periods(desk: _Desk, class_id: int) -> list[Period]:
    """Published, occupied and group hours of the class (F6-R21, W02)."""
    busy = []
    for lesson in desk.editor.lessons:
        classes = lesson.class_ids
        if classes is None:
            assignment = desk.editor.assignments.get(lesson.assignment_id)
            classes = assignment.class_ids if assignment else ()
        if class_id in classes:
            busy.append(lesson.period)
    busy.extend(row.period for row in desk.editor.occupied if class_id in row.class_ids)
    rules = desk.editor.snapshot.school_rules
    if rules is not None:
        busy.extend(row.period for row in rules.group_lessons if class_id in row.class_ids)
    return busy


async def week_offers(
    db: AsyncSession,
    organization_id: int,
    *,
    class_id: int,
    week_start: date,
    now_utc: datetime,
) -> list[schemas.LessonWeekOfferSlotRead]:
    """Every empty hour of one class week with the subjects that can fill it (W02)."""
    year, version = await _active(db, organization_id)
    week = _week(week_start)
    desk = await _load(
        db,
        organization_id,
        year,
        version,
        SnapshotScope(week, class_ids=frozenset({class_id})),
        now_utc,
    )
    snapshot = desk.editor.snapshot
    busy = _busy_periods(desk, class_id)
    periods = [
        period
        for period in _class_periods(desk, class_id, week)
        if not snapshot.blocked_on(class_id, period.school_date)
        and not (snapshot.now_utc is not None and period.start_utc <= snapshot.now_utc)
        and not any(row.overlaps(period) for row in busy)
    ]
    if not periods:
        return []
    units = _offer_units(desk, class_id)
    outdated = {
        unit.assignment_id: await _outdated(db, organization_id, desk, unit.assignment_id, now_utc)
        for unit, _, _ in units
    }
    slots = []
    for hour in periods:
        offers = [
            _offer(
                desk,
                unit,
                payer,
                missing,
                desk.period(unit, hour.school_date, hour.start_local, hour.end_local),
                outdated[unit.assignment_id],
            )
            for unit, payer, missing in units
        ]
        slots.append((hour, offers))
    names = await _offer_names(
        db, organization_id, [offer for _, offers in slots for offer in offers]
    )
    return [
        schemas.LessonWeekOfferSlotRead(
            date=hour.school_date,
            start_time=hour.start_local,
            end_time=hour.end_local,
            offers=[_offer_read(row, names) for row in _sorted_offers(offers, names)],
        )
        for hour, offers in slots
    ]


async def list_edits(
    db: AsyncSession, organization_id: int, *, now_utc: datetime
) -> list[schemas.LessonEditRead]:
    """The last edits of the published timetable, newest first."""
    year, version = await active_year_and_version(db, organization_id)
    if version is None:
        return []
    events = models.SchedulerStateVersionEvent
    scope = _edits_of(organization_id, year.id, version.id)
    rows = (
        await db.execute(
            select(events, models.OrganizationMembership.organization_display_name)
            .outerjoin(
                models.OrganizationMembership,
                (models.OrganizationMembership.organization_id == events.organization_id)
                & (models.OrganizationMembership.id == events.changed_by_membership_id),
            )
            .where(*scope)
            .order_by(events.id.desc())
            .limit(HISTORY_LIMIT)
        )
    ).all()
    facts = [
        fact
        for event, _name in rows
        for fact in (event.before_metadata_json, event.after_metadata_json)
        if fact is not None
    ]
    described = dict(
        zip((id(fact) for fact in facts), await _describe(db, organization_id, facts), strict=True)
    )
    seen: set[str] = set()
    edits = []
    for event, name in rows:
        latest = event.entity_id not in seen
        seen.add(event.entity_id)
        before, after = event.before_metadata_json, event.after_metadata_json
        future = all(
            datetime.fromisoformat(fact["starts_at"]) > now_utc for fact in (before, after) if fact
        )
        edits.append(
            schemas.LessonEditRead(
                id=event.id,
                action=_ACTIONS[event.operation],
                undoes=(event.metadata_json or {}).get("undoes"),
                changed_at=event.changed_at,
                changed_by=name,
                before=described.get(id(before)),
                after=described.get(id(after)),
                can_undo=latest and future,
            )
        )
    return edits


# ---------------------------------------------------------------------- edits


async def move_lesson(
    db: AsyncSession,
    organization_id: int,
    request: schemas.LessonMoveRequest,
    *,
    membership_id: int,
    now_utc: datetime,
) -> schemas.LessonEditResult:
    desk, rows = await _open_shown(db, organization_id, request, [request.date], now_utc)
    before = desk.lesson(int(rows[0].stable_key))
    after = _moved(
        desk, before, request.date, request.start_time, request.end_time, request.room_id
    )
    return await _write(db, organization_id, desk, rows, before, after, membership_id)


async def remove_lesson(
    db: AsyncSession,
    organization_id: int,
    request: schemas.LessonShown,
    *,
    membership_id: int,
    now_utc: datetime,
) -> schemas.LessonEditResult:
    desk, rows = await _open_shown(db, organization_id, request, [], now_utc)
    before = desk.lesson(int(rows[0].stable_key))
    return await _write(db, organization_id, desk, rows, before, None, membership_id)


async def create_lesson(
    db: AsyncSession,
    organization_id: int,
    request: schemas.LessonCreateRequest,
    *,
    membership_id: int,
    now_utc: datetime,
) -> schemas.LessonEditResult:
    year, version = await _locked(db, organization_id)
    scope = SnapshotScope(_week(request.date), frozenset({request.assignment_id}))
    desk = await _load(db, organization_id, year, version, scope, now_utc)
    unit = desk.unit_of(request.assignment_id)
    if unit is None:
        raise AppError("not_found", "resource_not_found", "The assignment does not exist.")
    if await _outdated(db, organization_id, desk, unit.assignment_id, now_utc):
        raise _locked_error("OUTDATED")
    identity = await _next_identity(db, organization_id, year.id, version.id)
    after = _drafted(
        desk, unit, identity, request.date, request.start_time, request.end_time, request.room_id
    )
    return await _write(db, organization_id, desk, [], None, after, membership_id)


async def undo_edit(
    db: AsyncSession,
    organization_id: int,
    edit_id: int,
    *,
    membership_id: int,
    now_utc: datetime,
) -> schemas.LessonEditResult:
    """Make the opposite edit. Only the last one of a lesson, on the active version (W11)."""
    year, version = await _locked(db, organization_id)
    events = models.SchedulerStateVersionEvent
    scope = _edits_of(organization_id, year.id, version.id)
    event = await db.scalar(select(events).where(*scope, events.id == edit_id))
    last = event and await db.scalar(
        select(func.max(events.id)).where(*scope, events.entity_id == event.entity_id)
    )
    if event is None or last != event.id:
        raise AppError(
            "conflict", "lesson_edit_not_last", "The edit is not the last one of the lesson."
        )
    target, current = event.before_metadata_json, event.after_metadata_json
    days = [date.fromisoformat(fact["school_date"]) for fact in (target, current) if fact]
    if current is None:
        payers = frozenset(target["assignment_ids"])
        desk = await _load(
            db, organization_id, year, version, SnapshotScope(_week(*days), payers), now_utc
        )
        unit = desk.unit_of(min(payers))
        if unit is None or await _outdated(db, organization_id, desk, unit.assignment_id, now_utc):
            raise _locked_error("OUTDATED")
        rows, before = [], None
        after = _drafted(desk, unit, int(event.entity_id), *_slot(target, year), target["room_id"])
        after = replace(after, credit_minutes=min(after.credit_minutes, target["credit_minutes"]))
    else:
        rows = await _rows_of_key(db, organization_id, version, event.entity_id)
        if not rows:
            raise _changed_error(None)
        desk = await _open(db, organization_id, year, version, days, rows, now_utc)
        lock = await _lock_of(db, organization_id, desk, rows, now_utc)
        if lock is not None:
            raise _locked_error(lock)
        before = desk.lesson(int(event.entity_id))
        after = target and _moved(desk, before, *_slot(target, year), target["room_id"])
    return await _write(
        db,
        organization_id,
        desk,
        rows,
        before,
        after,
        membership_id,
        undoes=event.id,
        restored={**target, "given": event.metadata_json["given"]} if current is None else None,
    )


# ---------------------------------------------------------------------- reading


_NEW_LESSON = 2**53
_ACTIONS = {
    models.SchedulerStateChangeOperation.CREATE: "CREATE",
    models.SchedulerStateChangeOperation.UPDATE: "MOVE",
    models.SchedulerStateChangeOperation.DELETE: "REMOVE",
}


def _week(*days: date) -> frozenset[date]:
    """The whole weeks of ``days``, Monday to Sunday."""
    return frozenset(
        day - timedelta(days=day.weekday() - offset) for day in days for offset in range(7)
    )


async def _active(
    db: AsyncSession, organization_id: int
) -> tuple[models.SchedulerSchoolYear, SchedulerVersionV1]:
    year, version = await active_year_and_version(db, organization_id)
    if version is None:
        raise AppError("conflict", "lesson_edit_no_schedule", "There is no published timetable.")
    return year, version


async def _locked(
    db: AsyncSession, organization_id: int
) -> tuple[models.SchedulerSchoolYear, SchedulerVersionV1]:
    """Lock year, state and version, in the order of every other change (W10)."""
    year = await SchedulerStateService(db).get_active_school_year(organization_id, for_update=True)
    if year is not None:
        await lock_school_year_state(db, organization_id, year.id)
    year, version = await _active(db, organization_id)
    await db.refresh(version, with_for_update=True)
    if version.status != "ACTIVE":
        raise _changed_error(None)
    return year, version


async def _stored_rows(
    db: AsyncSession, organization_id: int, version: SchedulerVersionV1, lesson_id: int
) -> list[SchedulerLessonV1]:
    """The row of each class of the published lesson that ``lesson_id`` belongs to."""
    key = await db.scalar(
        select(SchedulerLessonV1.stable_key).where(
            SchedulerLessonV1.organization_id == organization_id,
            SchedulerLessonV1.version_id == version.id,
            SchedulerLessonV1.id == lesson_id,
        )
    )
    rows = [] if key is None else await _rows_of_key(db, organization_id, version, key)
    if not rows:
        raise _changed_error(None)
    return rows


async def _rows_of_key(
    db: AsyncSession, organization_id: int, version: SchedulerVersionV1, key: str
) -> list[SchedulerLessonV1]:
    return list(
        await db.scalars(
            select(SchedulerLessonV1)
            .where(
                SchedulerLessonV1.organization_id == organization_id,
                SchedulerLessonV1.version_id == version.id,
                SchedulerLessonV1.stable_key == key,
            )
            .order_by(SchedulerLessonV1.id)
            .execution_options(populate_existing=True)
        )
    )


async def _open(
    db: AsyncSession,
    organization_id: int,
    year: models.SchedulerSchoolYear,
    version: SchedulerVersionV1,
    days: Sequence[date],
    rows: Sequence[SchedulerLessonV1],
    now_utc: datetime,
) -> _Desk:
    scope = SnapshotScope(_week(*days), frozenset(row.assignment_id for row in rows))
    return await _load(db, organization_id, year, version, scope, now_utc)


async def _load(
    db: AsyncSession,
    organization_id: int,
    year: models.SchedulerSchoolYear,
    version: SchedulerVersionV1,
    scope: SnapshotScope,
    now_utc: datetime,
) -> _Desk:
    try:
        bundle = await load_snapshot(
            db,
            organization_id,
            strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
            now_utc=now_utc,
            school_year_id=year.id,
            scope=scope,
        )
    except SnapshotConfigurationError as exc:
        raise AppError(
            "conflict",
            "lesson_edit_unavailable",
            str(exc),
            public_context={"configuration_code": exc.code},
        ) from exc
    return _Desk(year, version, bundle, HandEditor(bundle.snapshot, bundle.outside_plan))


async def _open_shown(
    db: AsyncSession,
    organization_id: int,
    shown: schemas.LessonShown,
    days: Sequence[date],
    now_utc: datetime,
) -> tuple[_Desk, list[SchedulerLessonV1]]:
    """The lesson that the screen showed, if it is still there and can be edited."""
    year, version = await _locked(db, organization_id)
    rows = await _stored_rows(db, organization_id, version, shown.lesson_id)
    if (rows[0].starts_at, rows[0].room_id) != (shown.shown_starts_at, shown.shown_room_id):
        raise _changed_error(
            (await _describe(db, organization_id, [await _fact(db, organization_id, rows)]))[0]
        )
    desk = await _open(
        db, organization_id, year, version, [rows[0].school_date, *days], rows, now_utc
    )
    lock = await _lock_of(db, organization_id, desk, rows, now_utc)
    if lock is not None:
        raise _locked_error(lock)
    return desk, rows


async def _lock_of(
    db: AsyncSession,
    organization_id: int,
    desk: _Desk,
    rows: Sequence[SchedulerLessonV1],
    now_utc: datetime,
) -> str | None:
    """Why nobody can edit this lesson by hand (W06)."""
    if rows[0].starts_at <= now_utc:
        return Lock.STARTED.value
    recorded = await db.scalar(
        select(SchedulerLessonLogV1.id)
        .where(
            SchedulerLessonLogV1.organization_id == organization_id,
            SchedulerLessonLogV1.lesson_id.in_([row.id for row in rows]),
        )
        .limit(1)
    )
    if recorded is not None:
        return "RECORDED"
    lesson = desk.lesson(int(rows[0].stable_key))
    if lesson is None or await _outdated(db, organization_id, desk, lesson.assignment_id, now_utc):
        return "OUTDATED"
    lock = desk.editor.lock(lesson)
    return lock.value if lock else None


async def _outdated(
    db: AsyncSession, organization_id: int, desk: _Desk, unit_id: int, now_utc: datetime
) -> bool:
    """The teacher or the modules changed since the timetable was published.

    The next generation applies that change to every lesson of the unit. An edit in
    between would count hours that are no longer right.
    """
    recorded = select(SchedulerLessonLogV1.lesson_id).where(
        SchedulerLessonLogV1.organization_id == organization_id
    )
    rows = (
        await db.execute(
            select(SchedulerLessonV1.stable_key, SchedulerLessonV1.teacher_id)
            .where(
                SchedulerLessonV1.organization_id == organization_id,
                SchedulerLessonV1.version_id == desk.version.id,
                SchedulerLessonV1.assignment_id.in_(desk.payers(unit_id)),
                SchedulerLessonV1.starts_at > now_utc,
                SchedulerLessonV1.id.not_in(recorded),
            )
            .distinct()
        )
    ).all()
    planned = {row.lesson_id for row in desk.editor.lessons_of(unit_id)}
    teacher_id = desk.editor.assignments[unit_id].teacher_id
    if any(int(key) not in planned or owner != teacher_id for key, owner in rows):
        return True
    return desk.editor.missing_minutes(unit_id) < 0


def _moved(
    desk: _Desk, before: ScheduledLesson, day: date, start: time, end: time, room_id: int
) -> ScheduledLesson:
    unit = desk.editor.assignments[before.assignment_id]
    period = desk.period(unit, day, start, end)
    if period is None:
        raise _refused_error(Verdict((Refusal.OUT_OF_CALENDAR,)))
    return replace(before, period=period, room_id=room_id)


def _drafted(
    desk: _Desk, unit: Assignment, identity: int, day: date, start: time, end: time, room_id: int
) -> ScheduledLesson:
    period = desk.period(unit, day, start, end)
    if period is None:
        raise _refused_error(Verdict((Refusal.OUT_OF_CALENDAR,)))
    return replace(desk.editor.draft(unit.assignment_id, period, identity), room_id=room_id)


def _slot(fact: Mapping, year: models.SchedulerSchoolYear) -> tuple[date, time, time]:
    zone = ZoneInfo(year.timezone)
    start, end = (
        datetime.fromisoformat(fact[key]).astimezone(zone).time()
        for key in ("starts_at", "ends_at")
    )
    return date.fromisoformat(fact["school_date"]), start, end


async def _next_identity(
    db: AsyncSession, organization_id: int, year_id: int, version_id: int
) -> int:
    """A lesson key that no lesson of this version has, or had before it was removed."""
    events = models.SchedulerStateVersionEvent
    stored = await db.scalar(
        select(func.max(cast(SchedulerLessonV1.stable_key, BigInteger))).where(
            SchedulerLessonV1.organization_id == organization_id,
            SchedulerLessonV1.version_id == version_id,
        )
    )
    removed = await db.scalar(
        select(func.max(cast(events.entity_id, BigInteger))).where(
            *_edits_of(organization_id, year_id, version_id)
        )
    )
    return max(stored or 0, removed or 0) + 1


def _edits_of(organization_id: int, year_id: int, version_id: int) -> tuple:
    events = models.SchedulerStateVersionEvent
    return (
        events.organization_id == organization_id,
        events.school_year_id == year_id,
        events.entity_type == ENTITY_TYPE,
        events.metadata_json["version_id"].as_integer() == version_id,
    )


# ---------------------------------------------------------------------- writing


async def _write(
    db: AsyncSession,
    organization_id: int,
    desk: _Desk,
    rows: Sequence[SchedulerLessonV1],
    before: ScheduledLesson | None,
    after: ScheduledLesson | None,
    membership_id: int,
    *,
    undoes: int | None = None,
    restored: Mapping | None = None,
) -> schemas.LessonEditResult:
    """Judge the edit and write it, with its modules, unplaced hours and history.

    ``restored`` is the removed lesson that an undo brings back, with the ``given`` minutes
    that its removal put back to place.
    """
    if before is not None and after is not None:
        if (before.period, before.room_id) == (after.period, after.room_id):
            raise AppError("validation", "lesson_edit_same_place", "The lesson is already there.")
    verdict = desk.editor.judge(before, after, restoring=restored is not None)
    if not verdict.accepted:
        raise _refused_error(verdict)
    unit_id = (after or before).assignment_id
    edited = desk.editor.after_edit(before, after)
    slices = desk.editor.slices(unit_id, edited)
    fact_before = None
    if before is not None:
        fact_before = await _fact(db, organization_id, rows)
    row_ids = {
        row.lesson_id: tuple(desk.bundle.base_lesson_classes[row.lesson_id].values())
        for row in edited
        if row.lesson_id in desk.bundle.base_lesson_classes
    }
    if after is None:
        await _delete_rows(db, organization_id, rows)
    elif before is None:
        rows = await _insert_rows(db, organization_id, desk, after)
        row_ids[after.lesson_id] = tuple(row.id for row in rows)
        reserved = await _reserve_debt(db, organization_id, desk, rows, after, restored)
    else:
        await _move_rows(db, organization_id, rows, after)
    await _rewrite_slices(db, organization_id, desk, edited, slices, row_ids)
    placing = {}
    if before is None:
        placing["unplaced"] = await _take_unplaced(
            db, organization_id, desk, after, edited, reserved
        )
    elif after is None:
        placing["given"] = await _give_unplaced(db, organization_id, desk, before, edited)
    fact_after = None
    if after is not None:
        fact_after = await _fact(db, organization_id, rows)
    operation = models.SchedulerStateChangeOperation
    event = await record_scheduler_change(
        db,
        organization_id,
        entity_type=ENTITY_TYPE,
        entity_id=(after or before).lesson_id,
        operation=(
            operation.DELETE
            if after is None
            else operation.CREATE
            if before is None
            else operation.UPDATE
        ),
        before=fact_before,
        after=fact_after,
        changed_by_membership_id=membership_id,
        metadata={
            "version_id": desk.version.id,
            **({"undoes": undoes} if undoes else {}),
            **placing,
        },
    )
    state = (await _describe(db, organization_id, [fact_after]))[0] if fact_after else None
    await db.commit()
    return schemas.LessonEditResult(edit_id=event.id, lesson=state, notices=list(verdict.notices))


async def _delete_rows(
    db: AsyncSession, organization_id: int, rows: Sequence[SchedulerLessonV1]
) -> None:
    identifiers = [row.id for row in rows]
    for model, column in (
        (SchedulerRecoveryReservationV1, SchedulerRecoveryReservationV1.lesson_id),
        (SchedulerLessonSliceV1, SchedulerLessonSliceV1.lesson_id),
        (SchedulerLessonV1, SchedulerLessonV1.id),
    ):
        await db.execute(
            delete(model)
            .where(model.organization_id == organization_id, column.in_(identifiers))
            .execution_options(synchronize_session=False)
        )


async def _move_rows(
    db: AsyncSession,
    organization_id: int,
    rows: Sequence[SchedulerLessonV1],
    after: ScheduledLesson,
) -> None:
    await db.execute(
        update(SchedulerLessonV1)
        .where(
            SchedulerLessonV1.organization_id == organization_id,
            SchedulerLessonV1.id.in_([row.id for row in rows]),
        )
        .values(
            school_date=after.period.school_date,
            starts_at=after.period.start_utc,
            ends_at=after.period.end_utc,
            room_id=after.room_id,
        )
        .execution_options(synchronize_session=False)
    )
    for row in rows:
        await db.refresh(row)


async def _insert_rows(
    db: AsyncSession, organization_id: int, desk: _Desk, after: ScheduledLesson
) -> list[SchedulerLessonV1]:
    unit = desk.editor.assignments[after.assignment_id]
    rows = [
        SchedulerLessonV1(
            organization_id=organization_id,
            school_year_id=desk.year.id,
            version_id=desk.version.id,
            assignment_id=payer,
            teacher_id=unit.teacher_id,
            stable_key=str(after.lesson_id),
            school_date=after.period.school_date,
            starts_at=after.period.start_utc,
            ends_at=after.period.end_utc,
            room_id=after.room_id,
            physical_minutes=after.period.duration_minutes,
            credit_minutes=after.credit_minutes,
            teaching_unit_key=desk.unit_key(after.assignment_id),
        )
        for payer in desk.payers(after.assignment_id)
    ]
    db.add_all(rows)
    await db.flush()
    return rows


async def _rewrite_slices(
    db: AsyncSession,
    organization_id: int,
    desk: _Desk,
    edited: Sequence[ScheduledLesson],
    slices: Iterable[ModuleSlice],
    row_ids: Mapping[int, tuple[int, ...]],
) -> None:
    """Give the modules out again to the lessons ahead (F5-I09). A past lesson keeps its own."""
    by_lesson: dict[int, list[ModuleSlice]] = defaultdict(list)
    for piece in slices:
        by_lesson[piece.lesson_id].append(piece)
    now_utc = desk.editor.snapshot.now_utc
    changed = [
        row
        for row in edited
        if row.period.start_utc > now_utc
        and _pieces(row.slices) != _pieces(by_lesson[row.lesson_id])
    ]
    if not changed:
        return
    await db.execute(
        delete(SchedulerLessonSliceV1)
        .where(
            SchedulerLessonSliceV1.organization_id == organization_id,
            SchedulerLessonSliceV1.lesson_id.in_(
                [row_id for row in changed for row_id in row_ids[row.lesson_id]]
            ),
        )
        .execution_options(synchronize_session=False)
    )
    db.add_all(
        SchedulerLessonSliceV1(
            organization_id=organization_id,
            school_year_id=desk.year.id,
            lesson_id=row_id,
            module_id=piece.module_id,
            offset_minutes=piece.offset_minutes,
            minutes=piece.credit_minutes,
        )
        for row in changed
        for row_id in row_ids[row.lesson_id]
        for piece in by_lesson[row.lesson_id]
    )
    await db.flush()


def _pieces(slices: Iterable[ModuleSlice]) -> set[tuple[int, int, int]]:
    return {(row.module_id, row.offset_minutes, row.credit_minutes) for row in slices}


async def _take_unplaced(
    db: AsyncSession,
    organization_id: int,
    desk: _Desk,
    created: ScheduledLesson,
    edited: Sequence[ScheduledLesson],
    recovered: Mapping[int, int],
) -> list[dict]:
    """A new lesson takes its credit from the hours to place (F5-I02): what it took.

    The minutes that it recovers come from the debt first. An absence recorded after the
    publication left minutes in debt that are not hours to place.
    """
    taken = []
    for payer, stored in (await _stored_unplaced(db, organization_id, desk, created)).items():
        total = sum(row.unplaced_minutes for row in stored.values())
        old = {key: (row.unplaced_minutes, _cause(row)) for key, row in stored.items()}
        left = total - created.credit_minutes + recovered.get(payer, 0)
        new = await _set_unplaced(db, organization_id, desk, created, edited, payer, stored, left)
        taken += [
            {
                "assignment_id": payer,
                "module_id": key,
                "minutes": minutes - new.get(key, 0),
                **cause,
            }
            for key, (minutes, cause) in old.items()
            if minutes > new.get(key, 0)
        ]
    return taken


async def _give_unplaced(
    db: AsyncSession,
    organization_id: int,
    desk: _Desk,
    removed: ScheduledLesson,
    edited: Sequence[ScheduledLesson],
) -> list[dict]:
    """The credit of a removed lesson is to place again: all, or what its creation took."""
    events = models.SchedulerStateVersionEvent
    metadata = await db.scalar(
        select(events.metadata_json)
        .where(
            *_edits_of(organization_id, desk.year.id, desk.version.id),
            events.entity_id == str(removed.lesson_id),
            events.operation == models.SchedulerStateChangeOperation.CREATE,
        )
        .order_by(events.id.desc())
        .limit(1)
    )
    back = []
    for payer, stored in (await _stored_unplaced(db, organization_id, desk, removed)).items():
        given, causes = removed.credit_minutes, {}
        if metadata is not None:
            taken = [row for row in metadata["unplaced"] if row["assignment_id"] == payer]
            given = min(given, sum(row["minutes"] for row in taken))
            causes = {row["module_id"]: row for row in taken}
        total = sum(row.unplaced_minutes for row in stored.values()) + given
        await _set_unplaced(
            db, organization_id, desk, removed, edited, payer, stored, total, causes
        )
        back.append({"assignment_id": payer, "minutes": given})
    return back


async def _stored_unplaced(
    db: AsyncSession, organization_id: int, desk: _Desk, lesson: ScheduledLesson
) -> dict[int, dict[int, SchedulerVersionUnplacedV1]]:
    """The hours to place of the lesson's unit: ``assignment -> module -> row``."""
    stored = {payer: {} for payer in desk.payers(lesson.assignment_id)}
    unit = desk.editor.assignments[lesson.assignment_id]
    # A class can have two units with the same module: a joint one and its own.
    others = {
        key for key, unit_id in desk.bundle.unit_keys.items() if unit_id != unit.assignment_id
    }
    for row in await db.scalars(
        select(SchedulerVersionUnplacedV1).where(
            SchedulerVersionUnplacedV1.organization_id == organization_id,
            SchedulerVersionUnplacedV1.version_id == desk.version.id,
            SchedulerVersionUnplacedV1.assignment_id.in_(stored),
            SchedulerVersionUnplacedV1.module_id.in_([row.module_id for row in unit.modules]),
            SchedulerVersionUnplacedV1.teaching_unit_key.not_in(others),
        )
    ):
        stored[row.assignment_id][row.module_id] = row
    return stored


async def _set_unplaced(
    db: AsyncSession,
    organization_id: int,
    desk: _Desk,
    lesson: ScheduledLesson,
    edited: Sequence[ScheduledLesson],
    payer: int,
    stored: Mapping[int, SchedulerVersionUnplacedV1],
    total: int,
    causes: Mapping[int, Mapping] | None = None,
) -> dict[int, int]:
    """Leave ``total`` minutes to place, in the last modules that no lesson gives."""
    left, wanted = max(0, total), {}
    for row in reversed(desk.editor.unplaced(lesson.assignment_id, edited)):
        minutes = min(left, row.minutes)
        if minutes:
            wanted[row.module_id] = minutes
        left -= minutes
    for module_id, row in stored.items():
        if module_id not in wanted:
            await db.delete(row)
    for module_id, minutes in wanted.items():
        if module_id in stored:
            stored[module_id].unplaced_minutes = minutes
            continue
        cause = (causes or {}).get(module_id, {})
        db.add(
            SchedulerVersionUnplacedV1(
                organization_id=organization_id,
                school_year_id=desk.year.id,
                version_id=desk.version.id,
                assignment_id=payer,
                teaching_unit_key=desk.unit_key(lesson.assignment_id),
                module_id=module_id,
                unplaced_minutes=minutes,
                cause_code=cause.get("cause_code", REMOVED_BY_HAND),
                cause_detail=cause.get("cause_detail"),
                created_at=desk.editor.snapshot.now_utc,
            )
        )
    await db.flush()
    return wanted


def _cause(row: SchedulerVersionUnplacedV1) -> dict[str, str | None]:
    return {"cause_code": row.cause_code, "cause_detail": row.cause_detail}


async def _reservations(
    db: AsyncSession, organization_id: int, rows: Sequence[SchedulerLessonV1]
) -> list[dict]:
    """The debt that this lesson recovers."""
    found = await db.scalars(
        select(SchedulerRecoveryReservationV1)
        .where(
            SchedulerRecoveryReservationV1.organization_id == organization_id,
            SchedulerRecoveryReservationV1.lesson_id.in_([row.id for row in rows]),
        )
        .order_by(SchedulerRecoveryReservationV1.id)
    )
    return [
        {"assignment_id": row.assignment_id, "debt_id": row.debt_id, "minutes": row.minutes}
        for row in found
    ]


async def _reserve_debt(
    db: AsyncSession,
    organization_id: int,
    desk: _Desk,
    rows: Sequence[SchedulerLessonV1],
    created: ScheduledLesson,
    restored: Mapping | None,
) -> dict[int, int]:
    """Recover open debt with a new lesson. Answers the minutes that are not hours to place.

    A lesson that never existed takes the oldest debt. A restored one takes back what it
    recovered, and other debt only for the credit that the hours to place cannot cover:
    without lessons for its debt, a unit with every hour placed stops the next generation.
    """
    row_of = {row.assignment_id: row for row in rows}
    open_debt, owners = await load_open_debt(db, organization_id, list(row_of))
    reservations = SchedulerRecoveryReservationV1
    held = select(reservations.debt_id, func.sum(reservations.minutes)).where(
        reservations.organization_id == organization_id,
        reservations.version_id == desk.version.id,
        reservations.debt_id.in_(open_debt),
    )
    held = dict((await db.execute(held.group_by(reservations.debt_id))).all())
    free = {debt_id: minutes - int(held.get(debt_id, 0)) for debt_id, minutes in open_debt.items()}
    minutes_of: dict[tuple[int, int], int] = defaultdict(int)
    reserved = dict.fromkeys(row_of, 0)

    def take(payer: int, debt_id: int, most: int) -> None:
        minutes = min(most, free.get(debt_id, 0), row_of[payer].credit_minutes - reserved[payer])
        if minutes > 0:
            minutes_of[payer, debt_id] += minutes
            reserved[payer] += minutes
            free[debt_id] -= minutes

    least = dict.fromkeys(row_of, created.credit_minutes)
    recovered = None
    if restored is not None:
        for item in restored["reservations"]:
            if item["assignment_id"] in row_of:
                take(item["assignment_id"], item["debt_id"], item["minutes"])
        given = {row["assignment_id"]: row["minutes"] for row in restored["given"]}
        recovered = {
            payer: min(minutes, restored["credit_minutes"] - given.get(payer, 0))
            for payer, minutes in reserved.items()
        }
        for payer, stored in (await _stored_unplaced(db, organization_id, desk, created)).items():
            least[payer] -= sum(row.unplaced_minutes for row in stored.values())
    for debt_id in sorted(open_debt):
        payer = owners[debt_id]
        take(payer, debt_id, least[payer] - reserved[payer])
    db.add_all(
        reservations(
            organization_id=organization_id,
            school_year_id=desk.year.id,
            version_id=desk.version.id,
            assignment_id=payer,
            lesson_id=row_of[payer].id,
            debt_id=debt_id,
            minutes=minutes,
        )
        for (payer, debt_id), minutes in minutes_of.items()
    )
    await db.flush()
    return reserved if recovered is None else recovered


# ---------------------------------------------------------------------- answers


async def _fact(db: AsyncSession, organization_id: int, rows: Sequence[SchedulerLessonV1]) -> dict:
    """One lesson as the history keeps it: identifiers and hours, never names."""
    first = rows[0]
    return {
        "lesson_id": first.id,
        "assignment_ids": sorted(row.assignment_id for row in rows),
        "teacher_id": first.teacher_id,
        "school_date": first.school_date.isoformat(),
        "starts_at": first.starts_at.isoformat(),
        "ends_at": first.ends_at.isoformat(),
        "room_id": first.room_id,
        "credit_minutes": first.credit_minutes,
        "reservations": await _reservations(db, organization_id, rows),
    }


async def _describe(
    db: AsyncSession, organization_id: int, facts: Sequence[Mapping]
) -> list[schemas.EditedLessonRead]:
    """The lessons of ``facts`` with the names that a person reads."""
    if not facts:
        return []
    timezone = await db.scalar(
        select(models.SchedulerSchoolYear.timezone).where(
            models.SchedulerSchoolYear.organization_id == organization_id,
            models.SchedulerSchoolYear.is_active.is_(True),
        )
    )
    zone = ZoneInfo(timezone)
    owners = {
        row.id: row
        for row in (
            await db.execute(
                select(
                    CurricularAssignment.id,
                    models.Subject.name.label("subject"),
                    models.Class.id.label("class_id"),
                    models.Class.name.label("class_name"),
                )
                .join(models.Subject, models.Subject.id == CurricularAssignment.subject_id)
                .join(models.Class, models.Class.id == CurricularAssignment.class_id)
                .where(
                    CurricularAssignment.organization_id == organization_id,
                    CurricularAssignment.id.in_(
                        {i for fact in facts for i in fact["assignment_ids"]}
                    ),
                )
            )
        ).all()
    }
    rooms = await _room_names(db, organization_id, {fact["room_id"] for fact in facts})
    teachers = await _teacher_names(db, organization_id, {fact["teacher_id"] for fact in facts})
    described = []
    for fact in facts:
        members = [owners[row] for row in fact["assignment_ids"] if row in owners]
        starts_at = datetime.fromisoformat(fact["starts_at"])
        described.append(
            schemas.EditedLessonRead(
                lesson_id=fact["lesson_id"],
                starts_at=starts_at,
                date=date.fromisoformat(fact["school_date"]),
                start_time=starts_at.astimezone(zone).time(),
                end_time=datetime.fromisoformat(fact["ends_at"]).astimezone(zone).time(),
                room_id=fact["room_id"],
                room_name=rooms.get(fact["room_id"]),
                subject_name=members[0].subject if members else None,
                teacher_name=teachers.get(fact["teacher_id"]),
                class_ids=sorted(row.class_id for row in members),
                class_names=sorted(row.class_name for row in members),
                credit_minutes=fact["credit_minutes"],
                recovers_debt=bool(fact["reservations"]),
            )
        )
    return described


async def _names(db: AsyncSession, organization_id: int, model, ids: Iterable[int]) -> dict:
    rows = await db.execute(
        select(model.id, model.name).where(
            model.organization_id == organization_id, model.id.in_(set(ids))
        )
    )
    return dict(rows.all())


async def _room_names(db: AsyncSession, organization_id: int, ids: Iterable[int]) -> dict:
    return await _names(db, organization_id, models.Room, ids)


async def _teacher_names(db: AsyncSession, organization_id: int, ids: Iterable[int]) -> dict:
    member = models.OrganizationMembership
    rows = await db.execute(
        select(models.Teacher.id, member.organization_display_name)
        .join(member, member.id == models.Teacher.organization_membership_id)
        .where(models.Teacher.organization_id == organization_id, models.Teacher.id.in_(set(ids)))
    )
    return dict(rows.all())


def _refused_error(verdict: Verdict) -> AppError:
    reasons = [row.value for row in verdict.refusals]
    return AppError(
        "conflict",
        "lesson_edit_refused",
        f"The edit breaks: {', '.join(reasons)}",
        public_context={"reasons": reasons},
    )


def _locked_error(lock: str) -> AppError:
    return AppError(
        "conflict",
        "lesson_edit_locked",
        f"The lesson cannot be edited by hand: {lock}",
        public_context={"lock": lock},
    )


def _changed_error(current: schemas.EditedLessonRead | None) -> AppError:
    return AppError(
        "conflict",
        "lesson_changed",
        "The lesson is no longer where the screen showed it.",
        public_context={"current": current.model_dump(mode="json") if current else None},
    )
