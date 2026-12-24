"""A proposal is written in batches, with the same rows in the same order."""

from collections import defaultdict
from datetime import UTC, datetime

from sqlalchemy import event, select

from app.scheduler.infrastructure.models import SchedulerLessonSliceV1, SchedulerLessonV1
from app.scheduler.infrastructure.operations import record_lesson_log
from app.services.scheduler_state_service import SchedulerStateService
from tests._support.db_fixtures import test_engine
from tests._support.scheduler_v1 import run_generation, seed_joint_school

REPAIR_NOW = datetime(2026, 9, 2, 12, tzinfo=UTC)
# 40 joint lessons, so 80 sister rows: far more than the statements allowed.
MODULE_MINUTES = 2000


async def _rows(db_session, seed, version_id):
    lessons = (
        await db_session.scalars(
            select(SchedulerLessonV1)
            .where(
                SchedulerLessonV1.organization_id == seed.base.organization.id,
                SchedulerLessonV1.version_id == version_id,
            )
            .order_by(SchedulerLessonV1.id)
        )
    ).all()
    slices = defaultdict(list)
    for row in await db_session.scalars(
        select(SchedulerLessonSliceV1)
        .where(SchedulerLessonSliceV1.lesson_id.in_([lesson.id for lesson in lessons]))
        .order_by(SchedulerLessonSliceV1.id)
    ):
        slices[row.lesson_id].append((row.module_id, row.offset_minutes, row.minutes))
    return lessons, slices


def _candidate_slices(lesson):
    return [(row.module_id, row.offset_minutes, row.credit_minutes) for row in lesson.slices]


async def test_a_proposal_stores_every_row_with_a_bounded_number_of_inserts(
    db_session, monkeypatch
):
    from app import scheduler_v1_worker as worker

    candidates, inserts = [], []
    persist = worker.persist_proposal

    async def spy(db, **kwargs):
        candidates.append(kwargs["candidate"])
        return await persist(db, **kwargs)

    def count(_conn, _cursor, statement, *_args):
        if statement.startswith("INSERT INTO scheduler_lesson_v1 "):
            inserts.append(statement)

    monkeypatch.setattr(worker, "persist_proposal", spy)
    seed = await seed_joint_school(db_session, module_minutes=MODULE_MINUTES)
    await db_session.commit()
    event.listen(test_engine.sync_engine, "before_cursor_execute", count)
    try:
        await run_generation(db_session, monkeypatch, seed.base, key="batch-first")
        first_version = int(seed.base.state.active_schedule_version_id)
        first, first_slices = await _rows(db_session, seed, first_version)
        first_inserts = len(inserts)

        assert len(first) == 2 * len(candidates[0].lessons) == 80
        assert 1 <= first_inserts <= 2
        assert [row.stable_key for row in first] == [
            str(lesson.lesson_id) for lesson in candidates[0].lessons for _sister in range(2)
        ]
        assert [first_slices[row.id] for row in first] == [
            _candidate_slices(lesson) for lesson in candidates[0].lessons for _sister in range(2)
        ]
        assert {row.assignment_id for row in first} == set(seed.assignment_ids)
        assert all(row.source_lesson_id is None for row in first)

        # The first weeks are taught, so the next version carries them as history.
        taught = sorted(first, key=lambda row: (row.starts_at, row.id))[:8:2]
        for lesson in taught:
            await record_lesson_log(
                db_session,
                seed.base.organization.id,
                membership_id=seed.base.membership.id,
                lesson_id=lesson.id,
                status="COMPLETED",
                summary="Aula dada.",
                notes=None,
                now_utc=lesson.ends_at,
                planning_relevant=True,
            )
            await db_session.commit()
        state = await SchedulerStateService(db_session).get_state(
            seed.base.organization.id, seed.base.year.id
        )
        await db_session.refresh(state)
        state.input_revision += 1
        state.planning_revision += 1
        await db_session.commit()
        inserts.clear()

        await run_generation(
            db_session, monkeypatch, seed.base, key="batch-repair", now=taught[-1].ends_at
        )
    finally:
        event.remove(test_engine.sync_engine, "before_cursor_execute", count)

    second, second_slices = await _rows(
        db_session, seed, int(seed.base.state.active_schedule_version_id)
    )
    planned = 2 * len(candidates[1].lessons)
    carried = second[planned:]
    assert carried, "The taught lessons outside the candidate are carried."
    assert len(inserts) <= 2
    assert [row.stable_key for row in second[:planned]] == [
        str(lesson.lesson_id) for lesson in candidates[1].lessons for _sister in range(2)
    ]
    assert [second_slices[row.id] for row in second[:planned]] == [
        _candidate_slices(lesson) for lesson in candidates[1].lessons for _sister in range(2)
    ]
    previous = {row.id: row for row in first}
    assert [row.source_lesson_id for row in carried] == sorted(
        row.source_lesson_id for row in carried
    )
    for row in carried:
        source = previous[row.source_lesson_id]
        assert (row.stable_key, row.assignment_id, row.starts_at, row.teaching_unit_key) == (
            source.stable_key,
            source.assignment_id,
            source.starts_at,
            source.teaching_unit_key,
        )
        assert second_slices[row.id] == first_slices[source.id]
