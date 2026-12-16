"""An update of a published timetable after a module changed teacher (S10b, F1-W06, W22, W23).

The update keeps every past lesson with the teacher who gave it and plans the
future with the current teachers. An assignment left without modules leaves the plan.
"""

import pytest
from sqlalchemy import select, update
from test_module_teacher_change import (
    _change,
    _lesson_in,
    _log_lesson,
    _teacher,
    _two_module_school,
)
from test_module_teachers import _credit, _select, _sync

from app import models
from app.scheduler.infrastructure.models import SchedulerLessonSliceV1, SchedulerLessonV1
from app.scheduler.infrastructure.proposals import approve_proposal
from app.scheduler.infrastructure.queries import current_proposal
from tests._support.scheduler_v1 import (
    MOMENT,
    add_class_sharing_subject,
    add_version,
    publish_schedule,
    run_job,
    seed_generatable_school,
    seed_joint_school,
)

pytestmark = pytest.mark.postgresql


async def _update(db_session, monkeypatch, seed, *, key: str, now=MOMENT) -> dict:
    """Run the update job; a proposal exists only when the search ended COMPLETE."""
    await run_job(db_session, monkeypatch, seed, key=key, now=now)
    proposal = await current_proposal(db_session, seed.organization.id)
    assert proposal is not None, "the update produced no proposal"
    assert proposal["strategy"] == "ADAPTIVE_RECOVERY"
    return proposal


async def _approve(db_session, seed, proposal, *, now=MOMENT) -> list[SchedulerLessonV1]:
    await approve_proposal(
        db_session,
        organization_id=seed.organization.id,
        proposal_id=proposal["proposal_id"],
        decided_by_membership_id=seed.membership.id,
        now_utc=now,
    )
    version_id = int(seed.state.active_schedule_version_id)
    return list(
        await db_session.scalars(
            select(SchedulerLessonV1)
            .where(
                SchedulerLessonV1.organization_id == seed.organization.id,
                SchedulerLessonV1.version_id == version_id,
            )
            .order_by(SchedulerLessonV1.id)
        )
    )


async def test_every_module_moved_away_from_an_assignment_without_history_ends_it(
    db_session, monkeypatch
):
    """R34: A had M1 and M2 published and gave nothing; M1 goes to B and M2 to C."""
    seed, second = await _two_module_school(db_session)
    teacher_a = seed.assignment.teacher_id
    await publish_schedule(db_session, monkeypatch, seed)
    teacher_b = await _teacher(db_session, seed, "Prof. B")
    teacher_c = await _teacher(db_session, seed, "Prof. C")
    await _change(
        db_session,
        seed,
        {"module_id": seed.module.id, "teacher_id": teacher_b.id},
        {"module_id": second.id, "teacher_id": teacher_c.id},
    )

    proposal = await _update(db_session, monkeypatch, seed, key="r34")
    lessons = await _approve(db_session, seed, proposal)

    assert {lesson.teacher_id for lesson in lessons} == {teacher_b.id, teacher_c.id}
    assert teacher_a not in {lesson.teacher_id for lesson in lessons}


async def _module(db_session, seed, name: str, order: int) -> models.Module:
    module = models.Module(
        organization_id=seed.organization.id,
        subject_id=seed.subject.id,
        name=name,
        required_minutes=100,
        order=order,
    )
    db_session.add(module)
    await db_session.flush()
    return module


async def _lessons_of(db_session, seed, version_id: int, module_id: int) -> list[SchedulerLessonV1]:
    return list(
        await db_session.scalars(
            select(SchedulerLessonV1)
            .join(SchedulerLessonSliceV1, SchedulerLessonSliceV1.lesson_id == SchedulerLessonV1.id)
            .where(
                SchedulerLessonV1.organization_id == seed.organization.id,
                SchedulerLessonV1.version_id == version_id,
                SchedulerLessonSliceV1.module_id == module_id,
            )
            .order_by(SchedulerLessonV1.id)
        )
    )


def _facts(lesson: SchedulerLessonV1) -> tuple:
    return (lesson.stable_key, lesson.starts_at, lesson.ends_at, lesson.teacher_id)


async def test_a_joint_module_moved_to_a_teacher_with_another_joint_module_keeps_the_past(
    db_session, monkeypatch
):
    """R36: A gave separate M0 and teaches joint M1; B teaches joint M2; M1 moves to B."""
    joint = await seed_joint_school(db_session, module_minutes=100)
    base = joint.base
    teacher_a = base.assignment.teacher_id
    teacher_b = await _teacher(db_session, base, "Prof. B")
    separate = await _module(db_session, base, "Module 0", order=2)
    joint_two = await _module(db_session, base, "Module 2", order=1)
    for link in joint.link_ids:
        await _select(db_session, base, link, separate.id)
        await _select(db_session, base, link, joint_two.id, teacher_id=teacher_b.id)
    await db_session.execute(
        models.joint_lesson_group_module.insert().values(
            organization_id=base.organization.id, group_id=joint.group_id, module_id=joint_two.id
        )
    )
    await _sync(db_session, base)
    await publish_schedule(db_session, monkeypatch, base)
    published_id = int(base.state.active_schedule_version_id)
    finished = await _lessons_of(db_session, base, published_id, separate.id)
    now = max(lesson.ends_at for lesson in finished)
    for lesson in finished:
        await _log_lesson(db_session, base, lesson, "COMPLETED")
    past_before = {
        _facts(lesson)
        for lesson in await _lessons_of(db_session, base, published_id, base.module.id)
        + await _lessons_of(db_session, base, published_id, joint_two.id)
        + finished
        if lesson.starts_at <= now
    }
    for class_id in (base.class_.id, joint.second_class.id):
        await _change(
            db_session,
            base,
            {"module_id": base.module.id, "teacher_id": teacher_b.id},
            class_id=class_id,
        )

    proposal = await _update(db_session, monkeypatch, base, key="r36", now=now)
    lessons = await _approve(db_session, base, proposal, now=now)

    assert {_facts(lesson) for lesson in lessons if lesson.starts_at <= now} == past_before
    assert {lesson.teaching_unit_key for lesson in lessons if lesson.starts_at > now} == {
        f"J:{joint.group_id}:{base.module.id}"
    }
    assert teacher_a not in {lesson.teacher_id for lesson in lessons if lesson.starts_at > now}


async def test_a_past_lesson_nobody_logged_in_a_closed_assignment_is_history_without_credit(
    db_session, monkeypatch
):
    """R43: the hours are closed at what was given and yesterday's lesson has no record: one warning, no failure."""
    seed = await seed_generatable_school(db_session, module_minutes=120)
    await add_class_sharing_subject(db_session, seed, name="B", module_minutes=120)
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson = await _lesson_in(db_session, seed, version, seed.module.id, key="9001", hour=9)
    await db_session.execute(
        update(SchedulerLessonSliceV1)
        .where(SchedulerLessonSliceV1.lesson_id == lesson.id)
        .values(offset_minutes=60)
    )
    await _credit(db_session, seed, seed.assignment.id, seed.module.id, 60, "given:first")
    await _change(db_session, seed, {"module_id": seed.module.id, "required_minutes": 60})
    await db_session.commit()
    now = lesson.ends_at

    proposal = await _update(db_session, monkeypatch, seed, key="r43", now=now)
    lessons = await _approve(db_session, seed, proposal, now=now)

    assert proposal["warnings"] == ["PAST_LESSON_WITHOUT_CREDIT"]
    assert [row.stable_key for row in lessons if row.starts_at <= now] == ["9001"]
