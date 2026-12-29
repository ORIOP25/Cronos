"""Multi-day teacher absence: preview and record (Phase 5 S5).

Both routes run the same calculation. Preview always rolls back its savepoint;
record keeps the changes only after the fingerprint matches. Every lesson of the
active version of the absent teacher in the period becomes one card per logical
lesson (joint siblings share one card). A card without a log, or with only a
reverted/automatic record, is new: the absence is recorded and its decision is
applied for real before the next card reads its candidates.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.core.exceptions import AppError
from app.scheduler.domain.serialization import payload_digest
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure.group_lessons import StoredGroupLesson, read_group_lessons
from app.scheduler.infrastructure.models import (
    LESSON_TEACHER_ID,
    CurricularAssignment,
    SchedulerGroupLessonV1,
    SchedulerLessonLogV1,
    SchedulerLessonV1,
    SchedulerVersionV1,
)
from app.scheduler.infrastructure.operations import (
    OperationsError,
    active_year_and_version,
    local_times,
    lock_school_year_state,
    record_lesson_log,
)
from app.scheduler.infrastructure.steady_reads import steady_reads
from app.scheduler.infrastructure.substitute_facts import LessonFacts, load_school_facts

NEW = "NEW"
KEPT_ABSENCE = "KEPT_ABSENCE"
KEPT_GIVEN = "KEPT_GIVEN"
GROUP = "GROUP"

CHANGED_CODE = "absence_period_changed"
CHANGED_DETAIL = "A lista de aulas mudou. Veja a lista atualizada."
NO_LESSONS_DETAIL = "Não há aulas nesses dias."
NO_NEW_LESSONS_DETAIL = "Não há aulas novas para registar."
TEACHER_NOT_FOUND_DETAIL = "Professor não encontrado."
NOT_PUBLISHED_DETAIL = "Ainda não existe um horário publicado para registar aulas."
SUGGEST_DATED_RULE_AFTER_DAYS = 5


@dataclass(frozen=True)
class CardDecision:
    decision: str
    substitute_teacher_id: int | None = None
    substitute_subject_id: int | None = None
    choice_refused: bool = False


@dataclass(frozen=True)
class LessonRow:
    lesson: SchedulerLessonV1
    assignment: CurricularAssignment
    subject: models.Subject
    class_model: models.Class
    room: models.Room
    log: SchedulerLessonLogV1 | None


@dataclass(frozen=True)
class CardSource:
    lesson_id: int
    starts_at: datetime
    date: date
    start_time: time
    end_time: time
    subject_name: str
    room_name: str
    classes: tuple[tuple[int, str], ...]
    state: str
    members: tuple[LessonRow, ...] = ()
    group_lesson: StoredGroupLesson | None = None


def row_state(log) -> str:
    """Operational card state of one class row from its v1 lesson log."""
    if log is None:
        return NEW
    if log.withdrawn_at is not None:
        return KEPT_ABSENCE
    if log.status == "REVOKED" or (log.status == "REJECTED" and log.decision is None):
        return NEW
    if log.status == "COMPLETED" and log.counted_automatically and log.decision is None:
        return NEW
    # A lesson given after a reverted absence still holds the old decision.
    if log.status in ("COMPLETED", "SUBMITTED") or log.decision == "GIVEN":
        return KEPT_GIVEN
    if log.status == "OCCURRENCE" or log.decision in ("GAP", "SUBSTITUTED"):
        return KEPT_ABSENCE
    return NEW


def card_state(row_states: Sequence[str]) -> str:
    """State of a logical lesson: new only when every one of its rows is new."""
    if all(state == NEW for state in row_states):
        return NEW
    if any(state == KEPT_ABSENCE for state in row_states):
        return KEPT_ABSENCE
    return KEPT_GIVEN


def _suggested(candidates: Sequence[Mapping]) -> CardDecision:
    if not candidates:
        return CardDecision("GAP")
    first = candidates[0]
    return CardDecision("SUBSTITUTED", first["teacher_id"], first["subject_id"])


def decide_card(
    choice: schemas.AbsenceChoice | None,
    candidates: Sequence[Mapping],
    without_choice: str,
) -> CardDecision:
    """Decision for one new card from its choice, else the period default."""
    if choice is None:
        if without_choice == "GAP":
            return CardDecision("GAP")
        return _suggested(candidates)
    if choice.decision == "GAP":
        return CardDecision("GAP")
    if choice.decision == "PENDING":
        return CardDecision("PENDING")
    pair = (choice.substitute_teacher_id, choice.substitute_subject_id)
    if any((row["teacher_id"], row["subject_id"]) == pair for row in candidates):
        return CardDecision("SUBSTITUTED", pair[0], pair[1])
    fallback = _suggested(candidates)
    return CardDecision(
        fallback.decision,
        fallback.substitute_teacher_id,
        fallback.substitute_subject_id,
        choice_refused=True,
    )


def absence_counts(lessons: Sequence[Mapping]) -> dict[str, int]:
    """Card totals: NEW by decision and every KEPT_* card as kept."""
    counts = {"substituted": 0, "gaps": 0, "pending": 0, "kept": 0}
    for card in lessons:
        state = card["state"]
        if state in (KEPT_ABSENCE, KEPT_GIVEN):
            counts["kept"] += 1
            continue
        if state != NEW:
            continue
        decision = card["decision"]
        if decision == "SUBSTITUTED":
            counts["substituted"] += 1
        elif decision == "GAP":
            counts["gaps"] += 1
        elif decision == "PENDING":
            counts["pending"] += 1
    return counts


def class_days(lessons: Sequence[Mapping]) -> int:
    """Different lesson dates with class cards (GROUP cards do not count)."""
    return len(
        {card["date"] for card in lessons if card["state"] in (NEW, KEPT_ABSENCE, KEPT_GIVEN)}
    )


def _changed_error() -> AppError:
    return AppError(kind="conflict", code=CHANGED_CODE, detail=CHANGED_DETAIL)


def _validation_error(detail: str) -> AppError:
    return AppError(kind="validation", code="validation_error", detail=detail)


def _teacher_not_found() -> AppError:
    return AppError(kind="not_found", code="resource_not_found", detail=TEACHER_NOT_FOUND_DETAIL)


def _not_published_error() -> OperationsError:
    return OperationsError("scheduler_not_published", NOT_PUBLISHED_DETAIL, status_code=409)


def _in_period_hours(
    school_date: date,
    local_start: time,
    local_end: time,
    payload: schemas.AbsencePeriodRequest,
) -> bool:
    if (
        school_date == payload.date_from
        and payload.start_time is not None
        and local_end <= payload.start_time
    ):
        return False
    if (
        school_date == payload.date_to
        and payload.end_time is not None
        and local_start >= payload.end_time
    ):
        return False
    return True


async def _select_lesson_rows(
    db: AsyncSession,
    organization_id: int,
    year: models.SchedulerSchoolYear,
    version: SchedulerVersionV1,
    payload: schemas.AbsencePeriodRequest,
) -> list[LessonRow]:
    """One query on the period and the absent teacher, then hour filters."""
    query = (
        select(
            SchedulerLessonV1,
            CurricularAssignment,
            models.Subject,
            models.Class,
            models.Room,
            SchedulerLessonLogV1,
        )
        .join(
            CurricularAssignment,
            and_(
                CurricularAssignment.organization_id == organization_id,
                CurricularAssignment.school_year_id == SchedulerLessonV1.school_year_id,
                CurricularAssignment.id == SchedulerLessonV1.assignment_id,
            ),
        )
        .join(
            models.Subject,
            and_(
                models.Subject.organization_id == organization_id,
                models.Subject.id == CurricularAssignment.subject_id,
            ),
        )
        .join(
            models.Class,
            and_(
                models.Class.organization_id == organization_id,
                models.Class.id == CurricularAssignment.class_id,
            ),
        )
        .join(
            models.Room,
            and_(
                models.Room.organization_id == organization_id,
                models.Room.id == SchedulerLessonV1.room_id,
            ),
        )
        .outerjoin(
            SchedulerLessonLogV1,
            and_(
                SchedulerLessonLogV1.organization_id == organization_id,
                SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.id,
            ),
        )
        .where(
            SchedulerLessonV1.organization_id == organization_id,
            SchedulerLessonV1.school_year_id == year.id,
            SchedulerLessonV1.version_id == version.id,
            LESSON_TEACHER_ID == payload.teacher_id,
            SchedulerLessonV1.school_date >= payload.date_from,
            SchedulerLessonV1.school_date <= payload.date_to,
        )
        .order_by(SchedulerLessonV1.starts_at, SchedulerLessonV1.id)
    )
    zone = ZoneInfo(year.timezone)
    rows = [LessonRow(*values) for values in (await db.execute(query)).all()]
    return [
        row
        for row in rows
        if _in_period_hours(
            row.lesson.school_date,
            local_times(row.lesson, zone)[0],
            local_times(row.lesson, zone)[1],
            payload,
        )
    ]


def _lesson_card(members: Sequence[LessonRow], zone: ZoneInfo) -> CardSource:
    ordered = tuple(sorted(members, key=lambda row: row.lesson.id))
    primary = ordered[0]
    start_local, end_local = local_times(primary.lesson, zone)
    classes = tuple(
        sorted(
            {(row.class_model.id, row.class_model.name) for row in ordered},
            key=lambda row: (row[1], row[0]),
        )
    )
    return CardSource(
        lesson_id=primary.lesson.id,
        starts_at=primary.lesson.starts_at,
        date=primary.lesson.school_date,
        start_time=start_local,
        end_time=end_local,
        subject_name=primary.subject.name,
        room_name=primary.room.name,
        classes=classes,
        state=card_state([row_state(row.log) for row in ordered]),
        members=ordered,
    )


async def _group_cards(
    db: AsyncSession,
    organization_id: int,
    year: models.SchedulerSchoolYear,
    version: SchedulerVersionV1,
    payload: schemas.AbsencePeriodRequest,
) -> list[CardSource]:
    zone = ZoneInfo(year.timezone)
    rows = await read_group_lessons(
        db,
        organization_id,
        year.id,
        version.id,
        dates=(payload.date_from, payload.date_to, zone),
        teacher_id=payload.teacher_id,
    )
    kept: list[tuple[StoredGroupLesson, date, time, time]] = []
    for row in rows:
        start = row.starts_at.astimezone(zone)
        end = row.ends_at.astimezone(zone)
        start_time = time(start.hour, start.minute)
        end_time = time(end.hour, end.minute)
        if not _in_period_hours(start.date(), start_time, end_time, payload):
            continue
        kept.append((row, start.date(), start_time, end_time))
    if not kept:
        return []
    stable_keys = {row.stable_key for row, *_rest in kept}
    ids = dict(
        (
            await db.execute(
                select(SchedulerGroupLessonV1.stable_key, SchedulerGroupLessonV1.id).where(
                    SchedulerGroupLessonV1.organization_id == organization_id,
                    SchedulerGroupLessonV1.version_id == version.id,
                    SchedulerGroupLessonV1.stable_key.in_(stable_keys),
                )
            )
        ).all()
    )
    return [
        CardSource(
            lesson_id=ids[row.stable_key],
            starts_at=row.starts_at,
            date=school_date,
            start_time=start_time,
            end_time=end_time,
            subject_name=row.group_name,
            room_name=row.room_name,
            classes=tuple(sorted(row.classes, key=lambda item: (item[1], item[0]))),
            state=GROUP,
            group_lesson=row,
        )
        for row, school_date, start_time, end_time in kept
    ]


async def _card_sources(
    db: AsyncSession,
    organization_id: int,
    year: models.SchedulerSchoolYear,
    version: SchedulerVersionV1,
    payload: schemas.AbsencePeriodRequest,
) -> list[CardSource]:
    zone = ZoneInfo(year.timezone)
    rows = await _select_lesson_rows(db, organization_id, year, version, payload)
    grouped: dict[str, list[LessonRow]] = defaultdict(list)
    for row in rows:
        grouped[row.lesson.stable_key].append(row)
    cards = [_lesson_card(members, zone) for members in grouped.values()]
    cards.extend(await _group_cards(db, organization_id, year, version, payload))
    return sorted(cards, key=lambda card: (card.starts_at, card.lesson_id))


def _card_classes(card: CardSource) -> list[dict]:
    return [{"id": class_id, "name": name} for class_id, name in card.classes]


def _unchanged_card(card: CardSource) -> dict:
    return {
        "lesson_id": card.lesson_id,
        "date": card.date,
        "start_time": card.start_time,
        "end_time": card.end_time,
        "subject_name": card.subject_name,
        "room_name": card.room_name,
        "classes": _card_classes(card),
        "state": card.state,
        "decision": None,
        "substitute_teacher_id": None,
        "substitute_subject_id": None,
        "candidates": [],
        "choice_refused": False,
    }


def _candidate_payload(recommendations: Sequence[Mapping]) -> list[dict]:
    return [
        {
            "teacher_id": row["teacher_id"],
            "teacher_name": row["teacher_name"],
            "subject_id": row["subject_id"],
            "subject_name": row["subject_name"],
            "justification": row["justification"],
        }
        for row in recommendations
    ]


async def _record_new_card(
    db: AsyncSession,
    organization_id: int,
    card: CardSource,
    *,
    membership_id: int,
    moment: datetime,
) -> SchedulerLessonLogV1:
    """Record the absence once for the card and return its primary log."""
    await record_lesson_log(
        db,
        organization_id,
        membership_id=membership_id,
        lesson_id=card.lesson_id,
        status="OCCURRENCE",
        summary=None,
        notes=None,
        now_utc=moment,
        planning_relevant=True,
        enforce_switches=True,
    )
    lesson_ids = [row.lesson.id for row in card.members]
    logs = {
        row.lesson_id: row
        for row in (
            await db.scalars(
                select(SchedulerLessonLogV1)
                .where(
                    SchedulerLessonLogV1.organization_id == organization_id,
                    SchedulerLessonLogV1.lesson_id.in_(lesson_ids),
                )
                .execution_options(populate_existing=True)
            )
        ).all()
    }
    return logs[card.lesson_id]


async def _apply_card_decision(
    db: AsyncSession,
    organization_id: int,
    card: CardSource,
    log: SchedulerLessonLogV1,
    decision: CardDecision,
    found: tuple[Mapping, models.SchedulerSchoolYear, SchedulerVersionV1],
    *,
    membership_id: int,
    moment: datetime,
    facts: LessonFacts,
) -> None:
    if decision.decision == "PENDING":
        return
    payload = schemas.LessonOccurrenceUpdate(
        status=models.LessonOccurrenceStatus(decision.decision),
        version=log.revision,
        substitute_teacher_id=decision.substitute_teacher_id,
        substitute_subject_id=decision.substitute_subject_id,
        class_ids=[row.class_model.id for row in card.members] if len(card.members) > 1 else None,
    )
    await occurrences_v1.decide_occurrence(
        db,
        organization_id,
        log.id,
        payload,
        found,
        moment,
        decided_by_membership_id=membership_id,
        facts=facts,
    )


async def _run_absence_period(
    db: AsyncSession,
    organization_id: int,
    payload: schemas.AbsencePeriodRequest,
    *,
    membership_id: int,
    moment: datetime,
) -> dict:
    teacher_name = await db.scalar(
        select(models.Teacher.name).where(
            models.Teacher.organization_id == organization_id,
            models.Teacher.id == payload.teacher_id,
        )
    )
    if teacher_name is None:
        raise _teacher_not_found()
    year, version = await active_year_and_version(db, organization_id)
    if year is None or version is None:
        raise _not_published_error()
    # Repository lock order: the school-year state row before lessons and logs.
    await lock_school_year_state(db, organization_id, year.id)

    cards = await _card_sources(db, organization_id, year, version, payload)
    new_ids = {card.lesson_id for card in cards if card.state == NEW}
    choices = {choice.lesson_id: choice for choice in payload.choices}
    if any(lesson_id not in new_ids for lesson_id in choices):
        raise _changed_error()

    school_facts = (
        await load_school_facts(db, organization_id)
        if any(card.state == NEW for card in cards)
        else None
    )
    lessons: list[dict] = []
    for card in cards:
        if card.state != NEW:
            lessons.append(_unchanged_card(card))
            continue
        log = await _record_new_card(
            db,
            organization_id,
            card,
            membership_id=membership_id,
            moment=moment,
        )
        item = await occurrences_v1.get_occurrence(db, organization_id, log.id, moment)
        recommendations, facts = await occurrences_v1.rank_substitutes(
            db, organization_id, item, year, version, school_facts, moment
        )
        # A substitution needs a block of the grid: without one, every choice is refused.
        candidates = _candidate_payload(recommendations) if item["timeslot_id"] else []
        decision = decide_card(choices.get(card.lesson_id), candidates, payload.without_choice)
        await _apply_card_decision(
            db,
            organization_id,
            card,
            log,
            decision,
            (item, year, version),
            membership_id=membership_id,
            moment=moment,
            facts=facts,
        )
        lessons.append(
            {
                "lesson_id": card.lesson_id,
                "date": card.date,
                "start_time": card.start_time,
                "end_time": card.end_time,
                "subject_name": card.subject_name,
                "room_name": card.room_name,
                "classes": _card_classes(card),
                "state": NEW,
                "decision": decision.decision,
                "substitute_teacher_id": (
                    decision.substitute_teacher_id if decision.decision == "SUBSTITUTED" else None
                ),
                "substitute_subject_id": (
                    decision.substitute_subject_id if decision.decision == "SUBSTITUTED" else None
                ),
                "candidates": candidates,
                "choice_refused": decision.choice_refused,
            }
        )

    counts = absence_counts(lessons)
    days = class_days(lessons)
    result = {
        "teacher_id": payload.teacher_id,
        "teacher_name": teacher_name,
        "date_from": payload.date_from,
        "date_to": payload.date_to,
        "class_days": days,
        "suggest_dated_rule": days > SUGGEST_DATED_RULE_AFTER_DAYS,
        "substituted": counts["substituted"],
        "gaps": counts["gaps"],
        "pending": counts["pending"],
        "kept": counts["kept"],
        "lessons": lessons,
    }
    result["fingerprint"] = payload_digest(result)
    return result


async def preview_absence_period(
    db: AsyncSession,
    organization_id: int,
    payload: schemas.AbsencePeriodRequest,
    *,
    membership_id: int,
    now_utc: datetime | None = None,
) -> dict:
    """Run the real calculation inside a savepoint and always undo it."""
    moment = now_utc or datetime.now(UTC)
    savepoint = await db.begin_nested()
    try:
        async with steady_reads(db):
            return await _run_absence_period(
                db, organization_id, payload, membership_id=membership_id, moment=moment
            )
    finally:
        await savepoint.rollback()
        db.expire_all()


async def record_absence_period(
    db: AsyncSession,
    organization_id: int,
    payload: schemas.AbsencePeriodRecordRequest,
    *,
    membership_id: int,
    now_utc: datetime | None = None,
) -> dict:
    """Keep the real calculation only when it matches the preview fingerprint."""
    moment = now_utc or datetime.now(UTC)
    savepoint = await db.begin_nested()
    try:
        async with steady_reads(db):
            result = await _run_absence_period(
                db, organization_id, payload, membership_id=membership_id, moment=moment
            )
        if result["fingerprint"] != payload.fingerprint:
            raise _changed_error()
        if any(card["choice_refused"] for card in result["lessons"]):
            raise _changed_error()
        if not result["lessons"]:
            raise _validation_error(NO_LESSONS_DETAIL)
        if not any(card["state"] == NEW for card in result["lessons"]):
            raise _validation_error(NO_NEW_LESSONS_DETAIL)
    except Exception:
        await savepoint.rollback()
        db.expire_all()
        raise
    await savepoint.commit()
    return result
