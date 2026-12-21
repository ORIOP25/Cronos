"""Availability marks for blocks that appear in a grid (W25).

Shared by the grid regeneration, the grid change proposal and the single new
timeslot, so a submitted teacher or class never ends up blank on a new block.
"""

from datetime import time

from sqlalchemy import literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.scheduler.domain.availability_marks import ADDITIONAL_SCORE, LESSONS_SCORE

_Signature = tuple[int, time, time]  # (day_of_week, start_time, end_time)
_Mark = tuple[int, int, int, _Signature]  # (resource_id, week, score, signature)


async def submitted_weeks(
    db: AsyncSession, organization_id: int, model
) -> dict[int, tuple[int, ...]]:
    """Weeks used by each teacher (or class) that submitted its availability."""
    columns = [model.id]
    if model is models.Teacher:
        columns.append(model.availability_alternation_start)
    rows = await db.execute(
        select(*columns).where(
            model.organization_id == organization_id,
            model.availability_submitted.is_(True),
        )
    )
    return {row[0]: (1, 2) if len(row) > 1 and row[1] is not None else (1,) for row in rows.all()}


async def marks_by_signature(
    db: AsyncSession, organization_id: int, timeslot_ids: set[int], table, owner_column
) -> list[_Mark]:
    """Snapshot stored marks by (resource, week, day, start, end) before the timeslot reset."""
    if not timeslot_ids:
        return []
    week = table.week if hasattr(table, "week") else literal(1)
    result = await db.execute(
        select(
            owner_column,
            week,
            table.score,
            models.Timeslot.day_of_week,
            models.Timeslot.start_time,
            models.Timeslot.end_time,
        )
        .join(models.Timeslot, models.Timeslot.id == table.timeslot_id)
        .where(
            table.organization_id == organization_id,
            models.Timeslot.organization_id == organization_id,
            models.Timeslot.id.in_(timeslot_ids),
        )
    )
    return [(rid, wk, score, (day, start, end)) for rid, wk, score, day, start, end in result.all()]


def marks_for_new_grid(
    previous: list[_Mark],
    old_signatures: set[_Signature],
    weeks_by_resource: dict[int, tuple[int, ...]],
    timeslots: list[models.Timeslot],
) -> list[tuple[int, int, int, int]]:
    """Return (resource, week, timeslot_id, score) rows for the regenerated grid.

    A new block that matches an old block by day/start/end keeps the old mark (or
    stays blank). A genuinely new block gets, for each submitted resource and each
    week it uses, Adicionais when it has Aulas that week and Aulas otherwise (W25).
    Resources that have not submitted, or that had no mark in the old grid of
    this building for that week, get no rows (F3-R25, F3-D19).
    """
    kept = {(rid, wk, sig): score for rid, wk, score, sig in previous}
    has_marks = {(rid, wk) for rid, wk, _, _ in previous}
    has_lessons = {(rid, wk) for rid, wk, score, _ in previous if score == LESSONS_SCORE}
    rows: list[tuple[int, int, int, int]] = []
    for slot in timeslots:
        signature = (slot.day_of_week, slot.start_time, slot.end_time)
        for resource_id, weeks in weeks_by_resource.items():
            for week in weeks:
                if (resource_id, week) not in has_marks:
                    continue
                if signature in old_signatures:
                    score = kept.get((resource_id, week, signature))
                elif (resource_id, week) in has_lessons:
                    score = ADDITIONAL_SCORE
                else:
                    score = LESSONS_SCORE
                if score is not None:
                    rows.append((resource_id, week, slot.id, score))
    return rows


async def add_marks_for_new_blocks(
    db: AsyncSession,
    organization_id: int,
    *,
    teacher_marks: list[_Mark],
    class_marks: list[_Mark],
    new_slots: list[models.Timeslot],
    old_signatures: set[_Signature] = frozenset(),
) -> None:
    """Add the marks of every submitted teacher and class on the given new blocks."""
    teacher_weeks = await submitted_weeks(db, organization_id, models.Teacher)
    class_weeks = await submitted_weeks(db, organization_id, models.Class)
    for teacher_id, week, timeslot_id, score in marks_for_new_grid(
        teacher_marks, old_signatures, teacher_weeks, new_slots
    ):
        db.add(
            models.Availability(
                organization_id=organization_id,
                teacher_id=teacher_id,
                timeslot_id=timeslot_id,
                week=week,
                score=score,
            )
        )
    for class_id, _week, timeslot_id, score in marks_for_new_grid(
        class_marks, old_signatures, class_weeks, new_slots
    ):
        db.add(
            models.ClassAvailability(
                organization_id=organization_id,
                class_id=class_id,
                timeslot_id=timeslot_id,
                score=score,
            )
        )
