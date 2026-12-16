"""An update of a published timetable after a module changed teacher (S10b, F1-W06, W22, W23).

The update keeps every past lesson with the teacher who gave it and plans the
future with the current teachers. An assignment left without modules leaves the plan.
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from test_module_teacher_change import (
    _change,
    _lesson_in,
    _log_lesson,
    _teacher,
    _two_module_school,
)
from test_module_teachers import _assignment_id, _credit, _select, _sync

from app import models
from app.core.task_keys import DEFAULT_REPAIR_WINDOW_DAYS
from app.scheduler.infrastructure.models import (
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
    SchedulerVersionV1,
)
from app.scheduler.infrastructure.progress import (
    load_executed_minutes,
    load_planning_requirements,
)
from app.scheduler.infrastructure.proposals import approve_proposal
from app.scheduler.infrastructure.queries import current_proposal
from tests._support.scheduler_v1 import (
    MOMENT,
    add_class_sharing_subject,
    add_lesson,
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


def _window_facts_of(lessons: list[SchedulerLessonV1]) -> set[tuple]:
    """Slot and teacher of the lessons inside the default stability window of MOMENT."""
    last = MOMENT.date() + timedelta(days=DEFAULT_REPAIR_WINDOW_DAYS)
    return {
        (lesson.stable_key, lesson.starts_at, lesson.ends_at, lesson.teacher_id)
        for lesson in lessons
        if lesson.school_date <= last
    }


async def _window_facts(db_session, seed) -> set[tuple]:
    version_id = int(seed.state.active_schedule_version_id)
    lessons = await db_session.scalars(
        select(SchedulerLessonV1).where(
            SchedulerLessonV1.organization_id == seed.organization.id,
            SchedulerLessonV1.version_id == version_id,
        )
    )
    return _window_facts_of(list(lessons))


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

    window_before = await _window_facts(db_session, seed)

    proposal = await _update(db_session, monkeypatch, seed, key="r34")
    lessons = await _approve(db_session, seed, proposal)

    assert {lesson.teacher_id for lesson in lessons} == {teacher_b.id, teacher_c.id}
    assert teacher_a not in {lesson.teacher_id for lesson in lessons}
    # The stability window keeps its slots: the lessons of M1 pass to B (A1).
    assert window_before
    assert {
        (key, starts_at, ends_at) for key, starts_at, ends_at, _ in _window_facts_of(lessons)
    } == {(key, starts_at, ends_at) for key, starts_at, ends_at, _ in window_before}
    assert {teacher for *_, teacher in _window_facts_of(lessons)} == {teacher_b.id}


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


async def test_a_teacher_change_keeps_every_lesson_of_the_window_with_the_new_teacher(
    db_session, monkeypatch
):
    """A1: A teaches a class, the link goes to B; the published dates inside the window stay."""
    seed = await seed_generatable_school(db_session, module_minutes=1500)
    await publish_schedule(db_session, monkeypatch, seed)
    teacher_b = await _teacher(db_session, seed, "Prof. B")
    window_before = await _window_facts(db_session, seed)
    await _change(db_session, seed, teacher_id=teacher_b.id)

    proposal = await _update(db_session, monkeypatch, seed, key="a1-link")
    lessons = await _approve(db_session, seed, proposal)

    assert window_before
    assert _window_facts_of(lessons) == {
        (key, starts_at, ends_at, teacher_b.id) for key, starts_at, ends_at, _ in window_before
    }


async def test_a_lesson_the_new_teacher_cannot_take_is_the_only_one_released(
    db_session, monkeypatch
):
    """A1: B already teaches another class at the time of one lesson: only that lesson goes."""
    seed = await seed_generatable_school(db_session, module_minutes=1500)
    await publish_schedule(db_session, monkeypatch, seed)
    teacher_b = await _teacher(db_session, seed, "Prof. B")
    window_before = await _window_facts(db_session, seed)
    busy = sorted(window_before, key=lambda row: row[1])[1]
    other_class, other_assignment, _ = await add_class_sharing_subject(
        db_session, seed, name="B", module_minutes=50
    )
    room_two = models.Room(
        name="Sala 2",
        capacity=25,
        organization_id=seed.organization.id,
        room_type_id=seed.room.room_type_id,
    )
    db_session.add(room_two)
    await db_session.flush()
    await _change(db_session, seed, class_id=other_class.id, teacher_id=teacher_b.id)
    busy_lesson = await add_lesson(
        db_session,
        seed,
        await db_session.get(SchedulerVersionV1, int(seed.state.active_schedule_version_id)),
        stable_key="9000001",
        school_date=busy[1].date(),
        start=busy[1],
        end=busy[2],
        room_id=room_two.id,
        assignment_id=other_assignment.id,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=busy_lesson.id,
            module_id=seed.module.id,
            offset_minutes=0,
            minutes=busy_lesson.credit_minutes,
        )
    )
    await _change(db_session, seed, teacher_id=teacher_b.id)

    proposal = await _update(db_session, monkeypatch, seed, key="a1-busy")
    lessons = await _approve(db_session, seed, proposal)

    first_class = [row for row in lessons if row.assignment_id == seed.assignment.id]
    assert _window_facts_of(first_class) == {
        (key, starts_at, ends_at, teacher_b.id)
        for key, starts_at, ends_at, _ in window_before - {busy}
    }


LATER = datetime(2026, 9, 10, 12, tzinfo=UTC)


def _past_slices(lessons: list[SchedulerLessonV1], slices: list[SchedulerLessonSliceV1]) -> set:
    """Key, start, teacher and slices of the lessons that started before LATER."""
    started = {row.id: row for row in lessons if row.starts_at <= LATER}
    return {
        (started[row.lesson_id].stable_key, started[row.lesson_id].teacher_id)
        + (row.module_id, row.offset_minutes, row.minutes)
        for row in slices
        if row.lesson_id in started
    }


async def _slices_of(db_session, seed, version_id: int):
    lessons = list(
        await db_session.scalars(
            select(SchedulerLessonV1).where(
                SchedulerLessonV1.organization_id == seed.organization.id,
                SchedulerLessonV1.version_id == version_id,
            )
        )
    )
    slices = list(
        await db_session.scalars(
            select(SchedulerLessonSliceV1).where(
                SchedulerLessonSliceV1.lesson_id.in_([row.id for row in lessons])
            )
        )
    )
    return lessons, slices


async def _executed_by_owner(db_session, seed, *teachers: int) -> dict[int, dict[int, int]]:
    """Minutes given per teacher and module, for the teachers' assignments of the class."""
    ids = {teacher: await _assignment_id(db_session, seed, teacher) for teacher in teachers}
    executed = await load_executed_minutes(db_session, seed.organization.id, list(ids.values()))
    return {teacher: executed.get(ids[teacher], {}) for teacher in teachers}


async def test_a_past_lesson_nobody_logged_keeps_the_assignment_of_its_teacher(
    db_session, monkeypatch
):
    """A2: A's past lesson of M1 is logged after M1 moved to B: it credits A, not B."""
    seed, _second = await _two_module_school(db_session)
    teacher_a = seed.assignment.teacher_id
    await publish_schedule(db_session, monkeypatch, seed)
    teacher_b = await _teacher(db_session, seed, "Prof. B")
    await _change(db_session, seed, {"module_id": seed.module.id, "teacher_id": teacher_b.id})
    proposal = await _update(db_session, monkeypatch, seed, key="a2", now=LATER)
    lessons = await _approve(db_session, seed, proposal, now=LATER)
    past = sorted((row for row in lessons if row.starts_at <= LATER), key=lambda row: row.starts_at)
    assert past
    assert {(row.assignment_id, row.teacher_id) for row in past} == {
        (seed.assignment.id, teacher_a)
    }

    await _log_lesson(db_session, seed, past[0], "COMPLETED")

    given = await _executed_by_owner(db_session, seed, teacher_a, teacher_b.id)
    assert given[teacher_a] == {seed.module.id: past[0].credit_minutes, _second.id: 0}
    assert given[teacher_b.id].get(seed.module.id, 0) == 0
    planning, _ = await load_planning_requirements(
        db_session,
        seed.organization.id,
        [await _assignment_id(db_session, seed, teacher_b.id)],
    )
    assert [row.required_minutes for rows in planning.values() for row in rows] == [
        1500 - past[0].credit_minutes
    ]


async def test_a_started_lesson_keeps_its_slices_when_its_module_moves_to_another_teacher(
    db_session, monkeypatch
):
    """A3: A keeps M2 and M1 goes to B: A's past lessons of M1 stay M1 and credit M1 when logged."""
    seed, _second = await _two_module_school(db_session)
    teacher_a = seed.assignment.teacher_id
    await publish_schedule(db_session, monkeypatch, seed)
    before = _past_slices(
        *await _slices_of(db_session, seed, int(seed.state.active_schedule_version_id))
    )
    teacher_b = await _teacher(db_session, seed, "Prof. B")
    await _change(db_session, seed, {"module_id": seed.module.id, "teacher_id": teacher_b.id})
    proposal = await _update(db_session, monkeypatch, seed, key="a3", now=LATER)
    lessons = await _approve(db_session, seed, proposal, now=LATER)

    after = _past_slices(
        *await _slices_of(db_session, seed, int(seed.state.active_schedule_version_id))
    )
    assert before
    assert after == before
    first = min((row for row in lessons if row.starts_at <= LATER), key=lambda row: row.starts_at)
    await _log_lesson(db_session, seed, first, "COMPLETED")
    given = await _executed_by_owner(db_session, seed, teacher_a)
    assert given[teacher_a] == {seed.module.id: first.credit_minutes, _second.id: 0}


async def test_a_past_lesson_nobody_logged_of_a_module_given_in_full_and_moved_has_no_credit(
    db_session, monkeypatch
):
    """A4 (R43): the hours are given in full and the module goes to B: yesterday's lesson is history."""
    seed = await seed_generatable_school(db_session, module_minutes=120)
    await add_class_sharing_subject(db_session, seed, name="B", module_minutes=120)
    teacher_b = await _teacher(db_session, seed, "Prof. B")
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson = await _lesson_in(db_session, seed, version, seed.module.id, key="9001", hour=9)
    await db_session.execute(
        update(SchedulerLessonSliceV1)
        .where(SchedulerLessonSliceV1.lesson_id == lesson.id)
        .values(offset_minutes=60)
    )
    await _credit(db_session, seed, seed.assignment.id, seed.module.id, 60, "given:first")
    await _change(
        db_session,
        seed,
        {"module_id": seed.module.id, "teacher_id": teacher_b.id, "required_minutes": 60},
    )
    await db_session.commit()
    now = lesson.ends_at

    proposal = await _update(db_session, monkeypatch, seed, key="a4", now=now)
    lessons = await _approve(db_session, seed, proposal, now=now)

    assert proposal["warnings"] == ["PAST_LESSON_WITHOUT_CREDIT"]
    past = [row for row in lessons if row.starts_at <= now]
    assert [(row.stable_key, row.starts_at, row.teacher_id) for row in past] == [
        ("9001", lesson.starts_at, lesson.teacher_id)
    ]


async def test_a_past_lesson_nobody_logged_that_no_unit_holds_is_history_with_one_warning(
    db_session, monkeypatch
):
    """A4: yesterday's lesson mixes M1 and M2, which now belong to B and C: kept, no credit, 1 warning."""
    seed, second = await _two_module_school(db_session, first=30, second=30)
    teacher_b = await _teacher(db_session, seed, "Prof. B")
    teacher_c = await _teacher(db_session, seed, "Prof. C")
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson = await _lesson_in(db_session, seed, version, seed.module.id, key="9001", hour=9)
    await db_session.execute(
        update(SchedulerLessonSliceV1)
        .where(SchedulerLessonSliceV1.lesson_id == lesson.id)
        .values(minutes=30)
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            module_id=second.id,
            offset_minutes=0,
            minutes=30,
        )
    )
    await _change(
        db_session,
        seed,
        {"module_id": seed.module.id, "teacher_id": teacher_b.id},
        {"module_id": second.id, "teacher_id": teacher_c.id},
    )
    await db_session.commit()
    now = lesson.ends_at

    proposal = await _update(db_session, monkeypatch, seed, key="a4-mixed", now=now)
    lessons = await _approve(db_session, seed, proposal, now=now)

    assert proposal["warnings"] == ["PAST_LESSON_WITHOUT_CREDIT"]
    assert [
        (row.stable_key, row.starts_at, row.teacher_id) for row in lessons if row.starts_at <= now
    ] == [("9001", lesson.starts_at, lesson.teacher_id)]
