"""Engine integration proofs for planned credit (phase 1, S19).

Covers F1-R21 (one single number across engine, class page, and dashboard),
F1-R27 (completed substitution stops reserving resources and demand),
F1-R32 (joint lesson with different hours given per class: 15 joint + 2 solo),
F1-R43 / W11 / W22 (uncredited past lessons and closed assignments), and
F1-R46 (36 classes, 1,050 hours/class, 5 weeks settled in < 30s).
"""

from __future__ import annotations

from datetime import date, time, timedelta
from time import perf_counter

import pytest
from joint_lesson_support import seed_joint_pair
from sqlalchemy import event, select, update
from test_lesson_approval import _joint_substitution
from test_module_teacher_change import _change, _credit, _lesson_in, _two_module_school
from test_opening_hours import _load
from test_planned_credit import (
    FIRST_DAY,
    NOW,
    _log,
    _past_lesson,
    _school,
    _settle,
    _teacher,
)
from test_planned_credit_absences import _block_of, _decide, _report, _substitution_school

from app import models, schemas
from app.scheduler.composition import generate_schedule
from app.scheduler.domain.candidate import SchedulingStrategy, UnavailableResource
from app.scheduler.domain.demand import ExecutionEntry, ModuleCredit
from app.scheduler.domain.results import OUTCOME_COMPLETE
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularRequirement,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
    SchedulerVersionV1,
)
from app.scheduler.infrastructure.operations import (
    adjust_class_progress,
    class_progress_map,
    record_lesson_log,
    record_operational_lesson_log,
)
from app.scheduler.infrastructure.planned_credit import (
    NO_ROOM_WARNING,
    CreditWarning,
    SettleResult,
    count_unsettled_past_lessons,
    settle_past_lessons,
)
from app.scheduler.infrastructure.progress import (
    MANUAL_ADJUST_PREFIX,
    load_executed_minutes,
    load_open_debt,
    record_execution,
)
from app.scheduler.infrastructure.proposals import approve_proposal
from app.scheduler.infrastructure.queries import current_proposal
from app.scheduler.infrastructure.snapshot import load_snapshot
from app.scheduler.infrastructure.substitute_facts import load_school_facts
from app.services import class_service, dashboard_service, room_type_service
from tests._support.db_fixtures import create_teacher_profile, get_school_room_type_id
from tests._support.scheduler_v1 import (
    MOMENT,
    add_class_sharing_subject,
    add_version,
    run_job,
    seed_generatable_school,
)

pytestmark = pytest.mark.postgresql


async def test_f1_r27_completed_substitution_stops_reserving_resources_and_demand(db_session):
    seed, _version, (lesson,), teacher, module, substitute = await _substitution_school(
        db_session, prefix="r27_snap"
    )
    lesson.stable_key = "1"
    seed.year.preferred_end_date = seed.year.hard_end_date
    db_session.add(
        models.Room(
            name="Auditório R27",
            capacity=60,
            organization_id=seed.organization.id,
            room_type_id=seed.room.room_type_id,
        )
    )
    await db_session.commit()
    block = await _block_of(db_session, lesson.id)
    assert block.execution_status == models.OperationalBlockExecutionStatus.PENDING_LOG

    before = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=lesson.starts_at,
        school_year_id=seed.year.id,
    )
    assert before.snapshot.executed_minutes[substitute.id][module.id] == 60
    for resource_type, resource_id in (
        (UnavailableResource.TEACHER, teacher.id),
        (UnavailableResource.ROOM, lesson.room_id),
        (UnavailableResource.CLASS, seed.class_.id),
    ):
        assert any(
            entry.period.start_utc <= lesson.starts_at and entry.period.end_utc >= lesson.ends_at
            for entry in before.snapshot.hard_unavailable_on(
                resource_type, resource_id, lesson.school_date
            )
        )

    result = await settle_past_lessons(db_session, seed.organization.id, seed.year, NOW)
    await db_session.commit()
    assert result == SettleResult(lessons=1, minutes=60)
    await db_session.refresh(block)
    assert block.execution_status == models.OperationalBlockExecutionStatus.COMPLETED

    after = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=NOW,
        school_year_id=seed.year.id,
    )
    assert after.snapshot.executed_minutes[substitute.id][module.id] == 60
    for resource_type, resource_id in (
        (UnavailableResource.TEACHER, teacher.id),
        (UnavailableResource.ROOM, lesson.room_id),
        (UnavailableResource.CLASS, seed.class_.id),
    ):
        assert not any(
            entry.period.start_utc <= lesson.starts_at and entry.period.end_utc >= lesson.ends_at
            for entry in after.snapshot.hard_unavailable_on(
                resource_type, resource_id, lesson.school_date
            )
        )


async def _credited_past_lessons(db_session, seed, assignment_id: int, *, now) -> list[int]:
    """Keys of the past lessons without a log that the engine counts as given."""
    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=now,
        school_year_id=seed.year.id,
    )
    return [
        row.lesson_id
        for row in bundle.snapshot.protected_lessons
        if row.assignment_id == assignment_id
    ]


async def test_a_planned_substitution_never_stands_for_a_past_lesson_nobody_logged(db_session):
    seed, version, (lesson,), _teacher, module, substitute = await _substitution_school(
        db_session, prefix="r27_past"
    )
    lesson.stable_key = "1"
    seed.year.preferred_end_date = seed.year.hard_end_date
    db_session.add(
        models.Room(
            name="Auditório R27",
            capacity=60,
            organization_id=seed.organization.id,
            room_type_id=seed.room.room_type_id,
        )
    )
    given = await _past_lesson(
        db_session, seed, version, index=-1, assignment_id=substitute.id, stable_key="2"
    )
    await db_session.execute(
        update(SchedulerLessonSliceV1)
        .where(SchedulerLessonSliceV1.lesson_id == given.id)
        .values(module_id=module.id)
    )
    await db_session.commit()
    now = lesson.starts_at - timedelta(hours=1)

    assert await _credited_past_lessons(db_session, seed, substitute.id, now=now) == [2]

    # Hours that the direction sets by hand after the lesson do stand for it.
    await db_session.execute(
        update(models.OrganizationSettings)
        .where(models.OrganizationSettings.organization_id == seed.organization.id)
        .values(lesson_logs_enabled=True)
    )
    await adjust_class_progress(
        db_session,
        seed.organization.id,
        seed.class_.id,
        [schemas.ClassProgressUpdate(module_id=module.id, hours_completed=1)],
        membership_id=seed.membership.id,
        now_utc=now,
    )
    await db_session.commit()
    assert await _credited_past_lessons(db_session, seed, substitute.id, now=now) == []


async def test_a_lesson_without_a_log_before_logged_ones_still_counts(db_session):
    seed, version = await _school(db_session, prefix="log_gap", logs_enabled=True)
    seed.year.preferred_end_date = seed.year.hard_end_date
    lessons = []
    for index in range(3):
        db_session.add(
            models.Timeslot(
                organization_id=seed.organization.id,
                day_of_week=(FIRST_DAY + timedelta(days=index)).weekday(),
                start_time=time(10, 0),
                end_time=time(11, 0),
            )
        )
        row = await _past_lesson(db_session, seed, version, index=index, stable_key=str(index + 1))
        await db_session.execute(
            update(SchedulerLessonSliceV1)
            .where(SchedulerLessonSliceV1.lesson_id == row.id)
            .values(offset_minutes=60 * index)
        )
        lessons.append(row)
    for row in lessons[1:]:
        await record_lesson_log(
            db_session,
            seed.organization.id,
            membership_id=seed.membership.id,
            lesson_id=row.id,
            status="COMPLETED",
            summary="Dada.",
            notes=None,
            now_utc=row.ends_at,
        )
    await db_session.commit()

    assert await _credited_past_lessons(db_session, seed, seed.assignment.id, now=NOW) == [1]


async def _two_past_lessons(db_session, *, prefix: str):
    """A school with lesson logs and two past lessons of one module, nobody logged them."""
    seed, version = await _school(db_session, prefix=prefix, logs_enabled=True)
    seed.year.preferred_end_date = seed.year.hard_end_date
    lessons = []
    for index in range(3):
        db_session.add(
            models.Timeslot(
                organization_id=seed.organization.id,
                day_of_week=(FIRST_DAY + timedelta(days=index)).weekday(),
                start_time=time(10, 0),
                end_time=time(11, 0),
            )
        )
    for index in range(2):
        row = await _past_lesson(db_session, seed, version, index=index, stable_key=str(index + 1))
        await db_session.execute(
            update(SchedulerLessonSliceV1)
            .where(SchedulerLessonSliceV1.lesson_id == row.id)
            .values(offset_minutes=60 * index)
        )
        lessons.append(row)
    await db_session.commit()
    return seed, version, lessons


async def _set_hours(db_session, seed, hours: float, *, now) -> None:
    await adjust_class_progress(
        db_session,
        seed.organization.id,
        seed.class_.id,
        [schemas.ClassProgressUpdate(module_id=seed.module.id, hours_completed=hours)],
        membership_id=seed.membership.id,
        now_utc=now,
    )
    await db_session.commit()


async def _record(db_session, seed, lesson, status: str, *, now) -> int:
    result = await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status=status,
        summary="Dada." if status == "COMPLETED" else None,
        notes=None,
        now_utc=now,
    )
    await db_session.commit()
    return result["credited_minutes"]


async def test_hours_set_by_hand_include_every_lesson_before_them(db_session):
    seed, version, lessons = await _two_past_lessons(db_session, prefix="hand_total")
    moment = lessons[1].ends_at

    # One hour in total, although two lessons have no log: the number is the truth.
    await _set_hours(db_session, seed, 1, now=moment)
    assert await _credited_past_lessons(db_session, seed, seed.assignment.id, now=moment) == []

    # The log that arrives later is kept and adds nothing.
    assert await _record(db_session, seed, lessons[1], "COMPLETED", now=NOW) == 0
    assert (await _log(db_session, lessons[1].id)).status == "COMPLETED"
    progress = await class_progress_map(db_session, seed.organization.id, seed.class_.id)
    assert progress == {seed.module.id: (60, 0)}

    # A lesson after the adjustment counts as always.
    later = await _past_lesson(db_session, seed, version, index=2, stable_key="3")
    assert await _credited_past_lessons(db_session, seed, seed.assignment.id, now=NOW) == [3]
    assert await _record(db_session, seed, later, "COMPLETED", now=NOW) == 60


async def test_a_lesson_already_in_the_total_keeps_its_hours_when_logged_again(db_session):
    seed, _version, (first, _second) = await _two_past_lessons(db_session, prefix="hand_again")
    assert await _record(db_session, seed, first, "COMPLETED", now=first.ends_at) == 60
    await _set_hours(db_session, seed, 5, now=first.ends_at)

    # An absence by mistake takes the hour out of the total, and the new log puts it back.
    await _record(db_session, seed, first, "OCCURRENCE", now=NOW)
    progress = await class_progress_map(db_session, seed.organization.id, seed.class_.id)
    assert progress == {seed.module.id: (240, 0)}
    assert await _record(db_session, seed, first, "COMPLETED", now=NOW) == 60
    progress = await class_progress_map(db_session, seed.organization.id, seed.class_.id)
    assert progress == {seed.module.id: (300, 0)}


async def test_turning_logs_off_never_counts_a_lesson_twice_after_a_total_by_hand(db_session):
    seed, _version, lessons = await _two_past_lessons(db_session, prefix="hand_off")
    await _set_hours(db_session, seed, 2, now=lessons[1].ends_at)
    await db_session.execute(
        update(models.OrganizationSettings)
        .where(models.OrganizationSettings.organization_id == seed.organization.id)
        .values(lesson_logs_enabled=False, lesson_approval_enabled=False)
    )
    await db_session.commit()

    assert await _settle(db_session, seed) == SettleResult()
    assert (await _log(db_session, lessons[0].id)).status == "COMPLETED"
    progress = await class_progress_map(db_session, seed.organization.id, seed.class_.id)
    assert progress == {seed.module.id: (120, 0)}


async def _last_hour_school(db_session, *, prefix: str):
    """The only hour of a subject has a substitution planned and a lesson two days later."""
    seed, version, (absent,), teacher, module, substitute = await _substitution_school(
        db_session, prefix=prefix, module_minutes=60
    )
    absent.stable_key = "1"
    seed.year.preferred_end_date = seed.year.hard_end_date
    db_session.add(
        models.Room(
            name="Auditório",
            capacity=60,
            organization_id=seed.organization.id,
            room_type_id=seed.room.room_type_id,
        )
    )
    extra = await _past_lesson(
        db_session, seed, version, index=1, assignment_id=substitute.id, stable_key="2"
    )
    extra.teacher_id = teacher.id
    db_session.add(
        models.Timeslot(
            organization_id=seed.organization.id,
            day_of_week=extra.starts_at.weekday(),
            start_time=time(10, 0),
            end_time=time(11, 0),
        )
    )
    await db_session.execute(
        update(SchedulerLessonSliceV1)
        .where(SchedulerLessonSliceV1.lesson_id == extra.id)
        .values(module_id=module.id)
    )
    await db_session.execute(
        update(models.OrganizationSettings)
        .where(models.OrganizationSettings.organization_id == seed.organization.id)
        .values(lesson_logs_enabled=True)
    )
    await db_session.commit()
    return seed, version, absent, extra, teacher, module, substitute


async def test_a_lesson_beyond_the_last_hour_stays_and_the_proposal_says_so(
    db_session, monkeypatch
):
    seed, _version, absent, extra, _teacher, module, substitute = await _last_hour_school(
        db_session, prefix="last_hour"
    )
    now = absent.starts_at - timedelta(hours=1)
    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=now,
        school_year_id=seed.year.id,
    )
    assert bundle.snapshot.executed_minutes[substitute.id][module.id] == 60
    assert 2 not in {row.lesson_id for row in bundle.snapshot.protected_lessons}
    assert [(row.class_id, row.day, row.minutes) for row in bundle.extra_lessons] == [
        (seed.class_.id, extra.school_date, 60)
    ]

    seed.state.planning_revision += 1
    await db_session.commit()
    await run_job(db_session, monkeypatch, seed, key="last-hour", now=now)
    proposal = await current_proposal(db_session, seed.organization.id)
    assert proposal is not None
    assert {
        "kind": "EXTRA_LESSON",
        "class_id": seed.class_.id,
        "day": extra.school_date.isoformat(),
        "minutes": 60,
        "subject_name": "Inglês",
    } in proposal["exceptions"]
    await approve_proposal(
        db_session,
        organization_id=seed.organization.id,
        proposal_id=proposal["proposal_id"],
        decided_by_membership_id=seed.membership.id,
        now_utc=now,
    )
    await db_session.refresh(seed.state)
    kept = await db_session.scalar(
        select(SchedulerLessonV1).where(
            SchedulerLessonV1.version_id == int(seed.state.active_schedule_version_id),
            SchedulerLessonV1.stable_key == "2",
        )
    )
    assert (kept.starts_at, kept.assignment_id) == (extra.starts_at, substitute.id)

    # Once it is given it is history: the next generation goes on and says no more about it.
    later = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=extra.ends_at,
        school_year_id=seed.year.id,
    )
    assert 2 not in {row.lesson_id for row in later.snapshot.protected_lessons}
    assert later.extra_lessons == ()


@pytest.mark.parametrize("substitution_first", [True, False])
async def test_both_lessons_of_the_last_hour_can_be_logged(db_session, substitution_first):
    seed, _version, absent, extra, _teacher, module, substitute = await _last_hour_school(
        db_session, prefix="last_logs"
    )
    block = await _block_of(db_session, absent.id)

    async def log_substitution() -> None:
        await record_operational_lesson_log(
            db_session,
            seed.organization.id,
            membership_id=seed.membership.id,
            operational_block_id=block.id,
            payload=schemas.LessonLogCreate(status="COMPLETED", summary="Dada."),
            now_utc=extra.ends_at,
        )
        await db_session.commit()

    if substitution_first:
        await log_substitution()
    credited = await _record(db_session, seed, extra, "COMPLETED", now=extra.ends_at)
    assert credited == (0 if substitution_first else 60)
    if not substitution_first:
        await log_substitution()

    await db_session.refresh(block)
    assert block.execution_status == models.OperationalBlockExecutionStatus.COMPLETED
    assert (await _log(db_session, extra.id)).status == "COMPLETED"
    executed = await load_executed_minutes(db_session, seed.organization.id, [substitute.id])
    assert executed[substitute.id] == {module.id: 60}


async def test_a_debt_that_a_planned_substitution_pays_never_refuses_the_generation(
    db_session, monkeypatch
):
    """The last lesson of the subject is missed too: the substitution gives the only hour."""
    seed, _version, absent, extra, _teacher_row, module, substitute = await _last_hour_school(
        db_session, prefix="last_gap"
    )
    await _report(db_session, seed, extra, now=absent.starts_at, teacher=False)
    await _decide(db_session, seed, extra, models.LessonOccurrenceStatus.GAP, now=absent.starts_at)

    async def open_debt() -> int:
        found, _owners = await load_open_debt(db_session, seed.organization.id, [substitute.id])
        return sum(found.values())

    block = await _block_of(db_session, absent.id)
    # The debt stays on record: it counts again if the substitution is cancelled.
    assert await open_debt() == 60
    seed.state.planning_revision += 1
    await db_session.commit()
    now = absent.starts_at - timedelta(hours=1)
    await run_job(db_session, monkeypatch, seed, key="last-gap", now=now)
    proposal = await current_proposal(db_session, seed.organization.id)
    assert proposal is not None
    await approve_proposal(
        db_session,
        organization_id=seed.organization.id,
        proposal_id=proposal["proposal_id"],
        decided_by_membership_id=seed.membership.id,
        now_utc=now,
    )
    await record_operational_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        operational_block_id=block.id,
        payload=schemas.LessonLogCreate(status="COMPLETED", summary="Dada."),
        now_utc=NOW,
    )
    await db_session.commit()
    executed = await load_executed_minutes(db_session, seed.organization.id, [substitute.id])
    assert executed[substitute.id] == {module.id: 60}
    assert await open_debt() == 0


async def test_an_extra_lesson_still_to_come_goes_to_the_new_teacher(db_session, monkeypatch):
    seed, _version, absent, extra, teacher, _module, substitute = await _last_hour_school(
        db_session, prefix="last_teacher"
    )
    new_teacher = await _teacher(
        db_session, seed, name="Prof. Inglês Novo", subject_ids=[substitute.subject_id]
    )
    substitute.teacher_id = new_teacher.id
    await db_session.execute(
        update(models.ClassSubjectLink)
        .where(
            models.ClassSubjectLink.class_id == seed.class_.id,
            models.ClassSubjectLink.subject_id == substitute.subject_id,
        )
        .values(teacher_id=new_teacher.id)
    )
    seed.state.planning_revision += 1
    await db_session.commit()
    now = absent.starts_at - timedelta(hours=1)
    await run_job(db_session, monkeypatch, seed, key="last-teacher", now=now)
    proposal = await current_proposal(db_session, seed.organization.id)
    assert "EXTRA_LESSON" in {row["kind"] for row in proposal["exceptions"]}
    await approve_proposal(
        db_session,
        organization_id=seed.organization.id,
        proposal_id=proposal["proposal_id"],
        decided_by_membership_id=seed.membership.id,
        now_utc=now,
    )
    await db_session.refresh(seed.state)
    kept = await db_session.scalar(
        select(SchedulerLessonV1).where(
            SchedulerLessonV1.version_id == int(seed.state.active_schedule_version_id),
            SchedulerLessonV1.stable_key == extra.stable_key,
        )
    )
    assert (extra.teacher_id, kept.teacher_id) == (teacher.id, new_teacher.id)


@pytest.mark.parametrize("by_hand", [True, False])
async def test_a_substitution_before_the_total_by_hand_adds_nothing(db_session, by_hand):
    seed, _version, (lesson,), _teacher, module, substitute = await _substitution_school(
        db_session, prefix="hand_sub"
    )
    lesson.stable_key = "1"
    seed.year.preferred_end_date = seed.year.hard_end_date
    db_session.add(
        models.Room(
            name="Auditório",
            capacity=60,
            organization_id=seed.organization.id,
            room_type_id=seed.room.room_type_id,
        )
    )
    settings = update(models.OrganizationSettings).where(
        models.OrganizationSettings.organization_id == seed.organization.id
    )
    await db_session.execute(settings.values(lesson_logs_enabled=True))
    await adjust_class_progress(
        db_session,
        seed.organization.id,
        seed.class_.id,
        [schemas.ClassProgressUpdate(module_id=module.id, hours_completed=1)],
        membership_id=seed.membership.id,
        now_utc=lesson.ends_at,
    )
    await db_session.commit()
    block = await _block_of(db_session, lesson.id)
    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=NOW,
        school_year_id=seed.year.id,
    )
    assert bundle.snapshot.executed_minutes[substitute.id][module.id] == 60
    waiting = await count_unsettled_past_lessons(db_session, seed.organization.id, seed.year, NOW)
    assert (waiting.lessons, waiting.minutes) == (0, 0)

    if by_hand:
        await record_operational_lesson_log(
            db_session,
            seed.organization.id,
            membership_id=seed.membership.id,
            operational_block_id=block.id,
            payload=schemas.LessonLogCreate(status="COMPLETED", summary="Dada."),
            now_utc=NOW,
        )
    else:
        await db_session.execute(settings.values(lesson_logs_enabled=False))
        assert await _settle(db_session, seed) == SettleResult()
    await db_session.commit()
    await db_session.refresh(block)
    assert block.execution_status == models.OperationalBlockExecutionStatus.COMPLETED
    executed = await load_executed_minutes(db_session, seed.organization.id, [substitute.id])
    assert executed[substitute.id] == {module.id: 60}


@pytest.mark.parametrize("by_hand", [True, False])
async def test_a_joint_substitution_counts_for_the_class_without_a_total_by_hand(
    db_session, by_hand
):
    seed, class_b, _lesson, _teacher_row, assignments, blocks = await _joint_substitution(
        db_session, prefix="hand_joint", switches_off=not by_hand
    )
    mine = assignments[seed.class_.id]
    module_id = await db_session.scalar(
        select(CurricularRequirement.module_id).where(
            CurricularRequirement.assignment_id == mine.id
        )
    )
    # The whole module, written for one class only after the lesson.
    await record_execution(
        db_session,
        seed.organization.id,
        seed.year.id,
        mine.id,
        ExecutionEntry(
            f"{MANUAL_ADJUST_PREFIX}one-class",
            1,
            seed.membership.id,
            "Horas",
            (ModuleCredit(module_id, 100),),
            recorded_at=NOW,
        ),
        planning_relevant=False,
    )
    await db_session.commit()

    if by_hand:
        await record_operational_lesson_log(
            db_session,
            seed.organization.id,
            membership_id=seed.membership.id,
            operational_block_id=blocks[seed.class_.id].id,
            payload=schemas.LessonLogCreate(status="COMPLETED", summary="Dada."),
            now_utc=NOW,
        )
        await db_session.commit()
    else:
        assert await _settle(db_session, seed) == SettleResult(lessons=1, minutes=50)

    ids = [mine.id, assignments[class_b.id].id]
    executed = await load_executed_minutes(db_session, seed.organization.id, ids)
    assert [sum(executed[row].values()) for row in ids] == [100, 50]


async def test_a_lesson_cut_by_hand_and_logged_again_gives_back_only_what_it_lost(db_session):
    seed, _version, lessons = await _two_past_lessons(db_session, prefix="hand_cut")
    for row in lessons:
        assert await _record(db_session, seed, row, "COMPLETED", now=lessons[1].ends_at) == 60
    # An hour and a half in total: half an hour comes out of the last lesson.
    await _set_hours(db_session, seed, 1.5, now=lessons[1].ends_at)
    await _record(db_session, seed, lessons[1], "OCCURRENCE", now=NOW)
    assert await _record(db_session, seed, lessons[1], "COMPLETED", now=NOW) == 30
    progress = await class_progress_map(db_session, seed.organization.id, seed.class_.id)
    assert progress == {seed.module.id: (90, 0)}


async def test_the_total_by_hand_of_a_module_that_changed_teacher_is_the_whole_total(db_session):
    seed, _version, lessons = await _two_past_lessons(db_session, prefix="hand_moved")
    await _record(db_session, seed, lessons[0], "COMPLETED", now=NOW)
    new_owner = await _teacher(db_session, seed, name="Prof. Novo", subject_ids=[seed.subject.id])
    await _change(db_session, seed, {"module_id": seed.module.id, "teacher_id": new_owner.id})
    await db_session.commit()

    for hours in (3, 10, 2, 0.5):
        await _set_hours(db_session, seed, hours, now=NOW)
        progress = await class_progress_map(db_session, seed.organization.id, seed.class_.id)
        assert progress == {seed.module.id: (hours * 60, 0)}


async def test_a_number_for_another_module_does_not_hold_a_lesson_of_a_moved_module(db_session):
    seed, module_two = await _two_module_school(db_session, first=600, second=600)
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson = await _lesson_in(db_session, seed, version, seed.module.id, key="1", hour=9)
    new_owner = await _teacher(db_session, seed, name="Prof. Novo", subject_ids=[seed.subject.id])
    await _change(db_session, seed, {"module_id": seed.module.id, "teacher_id": new_owner.id})
    await adjust_class_progress(
        db_session,
        seed.organization.id,
        seed.class_.id,
        [schemas.ClassProgressUpdate(module_id=module_two.id, hours_completed=1)],
        membership_id=seed.membership.id,
        now_utc=NOW,
    )
    await db_session.commit()

    assert await _record(db_session, seed, lesson, "COMPLETED", now=NOW) == 60
    progress = await class_progress_map(db_session, seed.organization.id, seed.class_.id)
    assert progress == {seed.module.id: (60, 0), module_two.id: (60, 0)}


async def test_a_subject_whose_last_hours_are_booked_is_not_suggested(db_session):
    seed, _version, absent, extra, teacher, _module, _substitute = await _last_hour_school(
        db_session, prefix="last_pick"
    )
    occurrence = await _log(db_session, absent.id)

    async def exclusions() -> list[str]:
        found = await occurrences_v1.get_substitute_diagnostics(
            db_session, seed.organization.id, occurrence.id
        )
        (candidate,) = [
            row
            for row in found["candidates"]
            if (row["teacher_id"], row["subject_name"]) == (teacher.id, "Inglês")
        ]
        return [row["code"] for row in candidate["exclusions"]]

    assert await exclusions() == ["hours_already_booked"]

    # The lesson that held the last hour was missed: the hour is free again.
    await _record(db_session, seed, extra, "OCCURRENCE", now=extra.ends_at)
    assert await exclusions() == []

    # A cancelled absence takes it again, unless the lesson left the timetable.
    log = await _log(db_session, extra.id)
    log.status = "REVOKED"
    await db_session.commit()
    assert await exclusions() == ["hours_already_booked"]
    log.withdrawn_at = NOW
    await db_session.commit()
    assert await exclusions() == []


async def test_only_the_protected_days_hold_the_last_hours(db_session):
    seed, version, absent, _extra, teacher, _module, _substitute = await _last_hour_school(
        db_session, prefix="last_window"
    )
    occurrence = await _log(db_session, absent.id)
    now = absent.starts_at - timedelta(hours=1)
    item = await occurrences_v1.get_occurrence(db_session, seed.organization.id, occurrence.id, now)

    async def suggested() -> list[int]:
        rows, _facts = await occurrences_v1.rank_substitutes(
            db_session,
            seed.organization.id,
            item,
            seed.year,
            version,
            await load_school_facts(db_session, seed.organization.id),
            now,
        )
        return [row["teacher_id"] for row in rows if row["subject_name"] == "Inglês"]

    assert await suggested() == []
    await db_session.execute(
        update(models.OrganizationSettings)
        .where(models.OrganizationSettings.organization_id == seed.organization.id)
        .values(repair_stability_window_days=0)
    )
    await db_session.commit()
    assert await suggested() == [teacher.id]


async def test_w11_completed_zero_credit_lesson_stays_history_on_adaptive_recovery(
    db_session, monkeypatch
):
    seed = await seed_generatable_school(
        db_session, clerk_user_id="w11_admin", clerk_org_id="w11_org", module_minutes=60
    )
    await add_class_sharing_subject(db_session, seed, name="B", module_minutes=120)
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            lesson_logs_enabled=False,
            lesson_approval_enabled=False,
        )
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    await _past_lesson(db_session, seed, version, index=0, minutes=60, stable_key="1")
    extra = await _past_lesson(db_session, seed, version, index=1, minutes=60, stable_key="2")
    await db_session.commit()

    settled = await settle_past_lessons(db_session, seed.organization.id, seed.year, NOW)
    await db_session.commit()
    assert settled == SettleResult(
        lessons=1, minutes=60, warnings=(CreditWarning(extra.id, NO_ROOM_WARNING),)
    )
    extra_log = await _log(db_session, extra.id)
    assert (extra_log.status, extra_log.counted_automatically) == ("COMPLETED", True)

    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=NOW,
        school_year_id=seed.year.id,
    )
    assert bundle.snapshot.executed_minutes[seed.assignment.id][seed.module.id] == 60
    assert bundle.snapshot.baseline_lessons == ()
    assert bundle.warnings == ()

    seed.state.planning_revision += 1
    await db_session.commit()
    await run_job(db_session, monkeypatch, seed, key="w11-recovery", now=NOW)
    proposal = await current_proposal(db_session, seed.organization.id)
    assert proposal is not None
    await approve_proposal(
        db_session,
        organization_id=seed.organization.id,
        proposal_id=proposal["proposal_id"],
        decided_by_membership_id=seed.membership.id,
        now_utc=NOW,
    )
    await db_session.refresh(seed.state)
    new_version_id = int(seed.state.active_schedule_version_id)
    carried_logs = (
        await db_session.scalars(
            select(SchedulerLessonV1)
            .where(
                SchedulerLessonV1.organization_id == seed.organization.id,
                SchedulerLessonV1.version_id == new_version_id,
                SchedulerLessonV1.stable_key.in_(("1", "2")),
            )
            .order_by(SchedulerLessonV1.stable_key)
        )
    ).all()
    assert [row.stable_key for row in carried_logs] == ["1", "2"]
    assert (await _log(db_session, carried_logs[0].id)).status == "COMPLETED"
    assert (await _log(db_session, carried_logs[1].id)).counted_automatically is True


async def test_f1_r43_closed_assignment_with_partial_overlap_and_unlogged_past_lesson_warns(
    db_session, monkeypatch
):
    seed = await seed_generatable_school(
        db_session, clerk_user_id="r43p_admin", clerk_org_id="r43p_org", module_minutes=600
    )
    await add_class_sharing_subject(db_session, seed, name="B", module_minutes=120)
    version = await add_version(db_session, seed, status="ACTIVE")
    # 570m credited + yesterday's 60m unlogged lesson starting at offset 540 (partial overlap)
    # and closed at 600m: must NOT raise EXECUTION_OVERLAPS_PROTECTED, becomes history with 1 warning.
    yesterday = await _lesson_in(db_session, seed, version, seed.module.id, key="9002", hour=9)
    await db_session.execute(
        update(SchedulerLessonSliceV1)
        .where(SchedulerLessonSliceV1.lesson_id == yesterday.id)
        .values(offset_minutes=540)
    )
    await _credit(db_session, seed, seed.assignment.id, seed.module.id, 570, "given:opening")
    await db_session.commit()
    now = yesterday.ends_at

    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=now,
        school_year_id=seed.year.id,
    )
    assert bundle.warnings == ("PAST_LESSON_WITHOUT_CREDIT",)

    await run_job(db_session, monkeypatch, seed, key="r43-partial", now=now)
    proposal = await current_proposal(db_session, seed.organization.id)
    assert proposal is not None
    assert proposal["warnings"] == ["PAST_LESSON_WITHOUT_CREDIT"]


async def test_f1_r21_one_single_number_across_engine_class_page_and_dashboard(db_session):
    seed, version = await _school(db_session, prefix="r21", logs_enabled=False, module_minutes=1500)
    seed.year.preferred_end_date = seed.year.hard_end_date
    seed.organization.first_real_schedule_approved_at = NOW
    db_session.add(
        models.Timeslot(
            organization_id=seed.organization.id,
            day_of_week=0,
            start_time=time(9, 0),
            end_time=time(10, 0),
        )
    )
    await db_session.commit()

    # 5 hours before Cronos (300m)
    await _load(db_session, seed, {"A": "5"})
    # 11 past lessons of 60m each: 10 auto-counted (600m), then 1 confirmed GAP (60m open debt)
    lessons = [
        await _past_lesson(
            db_session, seed, version, index=idx, minutes=60, stable_key=str(idx + 1)
        )
        for idx in range(11)
    ]
    await _report(db_session, seed, lessons[10], now=lessons[10].ends_at, teacher=False)
    settled = await _settle(db_session, seed)
    assert settled == SettleResult(lessons=10, minutes=600)
    await _decide(db_session, seed, lessons[10], models.LessonOccurrenceStatus.GAP, now=NOW)

    # 1. Class page
    progress = await class_progress_map(db_session, seed.organization.id, seed.class_.id)
    assert progress == {seed.module.id: (900, 60)}
    details = await class_service.get_class_full_details(
        db_session, seed.class_.id, seed.organization.id
    )
    subject = details["subjects"][0]
    module = subject["modules"][0]
    assert subject["completed_hours"] == 15.0
    assert module["hours_completed"] == 15.0
    assert module["hours_debt"] == 1.0
    assert module["hours_before_cronos"] == 5.0

    # 2. Dashboard
    summary = await dashboard_service.get_dashboard_summary(db_session, seed.organization.id)
    assert summary.mode == "OPERATIONAL"
    assert summary.class_progress[0].completed_hours == 15.0
    assert summary.class_progress[0].total_hours == 25.0
    assert summary.debts.total_hours_owed == 1.0
    assert summary.debts.total_gaps == 1

    # 3. Engine
    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=NOW,
        school_year_id=seed.year.id,
    )
    assert bundle.snapshot.executed_minutes[seed.assignment.id][seed.module.id] == 900
    assert sum(bundle.snapshot.open_debt_minutes.values()) == 60
    unit = bundle.snapshot.assignments[0]
    remaining = sum(m.required_minutes for m in unit.modules) - sum(
        bundle.snapshot.executed_minutes[unit.assignment_id].values()
    )
    assert remaining == 600


async def test_f1_r32_joint_module_with_different_hours_plans_joint_and_solo_deficit(db_session):
    seed, class_b, assignment_b, _group = await seed_joint_pair(
        db_session,
        clerk_user_id="r32_admin",
        clerk_org_id="r32_org",
        module_minutes=1500,
    )
    seed.year.preferred_end_date = date(2027, 6, 30)
    seed.year.hard_end_date = date(2027, 6, 30)
    seed.year.timezone = "UTC"
    # Replace 25-seat room with a 60-seat room eligible for both classes (20 + 20)
    big_room = models.Room(
        name="Auditório",
        capacity=60,
        organization_id=seed.organization.id,
        room_type_id=seed.room.room_type_id,
    )
    db_session.add(big_room)
    for weekday in range(5):
        for hour in (9, 10, 11, 14):
            db_session.add(
                models.Timeslot(
                    organization_id=seed.organization.id,
                    day_of_week=weekday,
                    start_time=time(hour, 0),
                    end_time=time(hour + 1, 0),
                )
            )
    await db_session.commit()

    # 10h (600m) given for class A, 8h (480m) given for class B
    await _credit(db_session, seed, seed.assignment.id, seed.module.id, 600, "r32:a")
    await _credit(db_session, seed, assignment_b.id, seed.module.id, 480, "r32:b")
    await db_session.commit()

    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        now_utc=MOMENT,
        school_year_id=seed.year.id,
    )
    result = generate_schedule(
        bundle.snapshot,
        bundle.periods,
        assess_recovery=False,
        stop_at_first_complete=True,
        time_limit_seconds=30.0,
    )
    assert result.outcome == OUTCOME_COMPLETE
    assert result.candidate is not None

    units_by_id = {unit.assignment_id: unit for unit in bundle.snapshot.assignments}
    joint_minutes = sum(
        lesson.credit_minutes
        for lesson in result.candidate.lessons
        if units_by_id[lesson.assignment_id].class_ids
        == tuple(sorted((seed.class_.id, class_b.id)))
    )
    solo_b_minutes = sum(
        lesson.credit_minutes
        for lesson in result.candidate.lessons
        if units_by_id[lesson.assignment_id].class_ids == (class_b.id,)
    )
    solo_a_minutes = sum(
        lesson.credit_minutes
        for lesson in result.candidate.lessons
        if units_by_id[lesson.assignment_id].class_ids == (seed.class_.id,)
    )
    assert joint_minutes == 900  # 15 joint hours
    assert solo_b_minutes == 120  # 2 solo hours for behind class B
    assert solo_a_minutes == 0


async def test_f1_r46_school_scale_36_classes_1050h_5_weeks_under_30_seconds(db_session):
    """36 classes, 1,050h/class (10 subjects * 105h), 5 weeks (15 lessons/assignment = 5,400 lessons)."""
    org = models.Organization(name="Scale School", plan_status="active")
    db_session.add(org)
    await db_session.flush()
    await room_type_service.ensure_initial_room_types(db_session, org.id)
    normal_type_id = await get_school_room_type_id(db_session, org.id, "Normal")
    course = models.Course(organization_id=org.id, name="Curso Escala", abbreviation="ESC")
    year = models.SchedulerSchoolYear(
        organization_id=org.id,
        label="2026/27",
        start_date=date(2026, 9, 1),
        preferred_end_date=date(2027, 6, 30),
        hard_end_date=date(2027, 7, 31),
        timezone="UTC",
        is_active=True,
    )
    room = models.Room(
        organization_id=org.id, name="Sala Escala", capacity=30, room_type_id=normal_type_id
    )
    db_session.add_all(
        [
            course,
            year,
            room,
            models.OrganizationSettings(
                organization_id=org.id,
                lesson_logs_enabled=False,
                lesson_approval_enabled=False,
            ),
        ]
    )
    await db_session.flush()
    state = models.SchedulerSchoolYearState(
        organization_id=org.id,
        school_year_id=year.id,
        school_year_publication_state=models.SchoolYearPublicationState.UNPUBLISHED,
    )
    db_session.add(state)
    await db_session.flush()

    subjects: list[models.Subject] = []
    modules_by_subject: dict[int, list[models.Module]] = {}
    teachers: list[models.Teacher] = []
    for s_idx in range(10):
        subject = models.Subject(
            organization_id=org.id, name=f"Disc {s_idx}", room_type_id=normal_type_id
        )
        db_session.add(subject)
        await db_session.flush()
        subjects.append(subject)
        # 3 modules * 35h (2100m) = 105h per subject -> 10 * 105h = 1,050h per class
        mods = [
            models.Module(
                organization_id=org.id,
                subject_id=subject.id,
                name=f"M{s_idx}-{m_idx}",
                required_minutes=2100,
                order=m_idx,
            )
            for m_idx in range(3)
        ]
        db_session.add_all(mods)
        await db_session.flush()
        modules_by_subject[subject.id] = mods
        teachers.append(
            await create_teacher_profile(
                db_session,
                organization_id=org.id,
                name=f"Prof Escala {s_idx}",
                subject_ids=[subject.id],
            )
        )

    classes = [
        models.Class(
            organization_id=org.id,
            name=f"10ESC-{c_idx}",
            size=20,
            start_year=2026,
            end_year=2029,
            grade_level=10,
            course_id=course.id,
        )
        for c_idx in range(36)
    ]
    db_session.add_all(classes)
    await db_session.flush()

    links: list[models.ClassSubjectLink] = []
    assignments: list[CurricularAssignment] = []
    for cls in classes:
        for s_idx, subject in enumerate(subjects):
            teacher = teachers[s_idx]
            links.append(
                models.ClassSubjectLink(
                    organization_id=org.id,
                    class_id=cls.id,
                    subject_id=subject.id,
                    grade_level=10,
                    teacher_id=teacher.id,
                )
            )
            assignments.append(
                CurricularAssignment(
                    organization_id=org.id,
                    school_year_id=year.id,
                    class_id=cls.id,
                    subject_id=subject.id,
                    teacher_id=teacher.id,
                )
            )
    db_session.add_all([*links, *assignments])
    await db_session.flush()

    link_by_pair = {(link.class_id, link.subject_id): link for link in links}
    csm_rows = []
    req_rows = []
    for assignment in assignments:
        link = link_by_pair[(assignment.class_id, assignment.subject_id)]
        for seq, mod in enumerate(modules_by_subject[assignment.subject_id]):
            csm_rows.append(
                {
                    "organization_id": org.id,
                    "class_subject_link_id": link.id,
                    "module_id": mod.id,
                }
            )
            req_rows.append(
                CurricularRequirement(
                    organization_id=org.id,
                    assignment_id=assignment.id,
                    module_id=mod.id,
                    sequence=seq + 1,
                    required_minutes=2100,
                    planned=True,
                )
            )
    await db_session.execute(models.class_subject_module.insert(), csm_rows)
    db_session.add_all(req_rows)

    version = SchedulerVersionV1(
        organization_id=org.id,
        school_year_id=year.id,
        origin="scale-test",
        status="ACTIVE",
        snapshot_digest="f" * 64,
        created_at=FIRST_DAY,
        approved_at=FIRST_DAY,
    )
    db_session.add(version)
    await db_session.flush()
    state.active_schedule_version_id = str(version.id)
    state.school_year_publication_state = models.SchoolYearPublicationState.PUBLISHED

    # 5 weeks * 3 lessons/week = 15 past lessons per assignment = 5,400 past lessons
    lesson_rows: list[SchedulerLessonV1] = []
    key_counter = 1
    for assignment in assignments:
        for idx in range(15):
            week, day_offset = divmod(idx, 3)
            start = FIRST_DAY + timedelta(days=week * 7 + day_offset)
            lesson_rows.append(
                SchedulerLessonV1(
                    organization_id=org.id,
                    school_year_id=year.id,
                    version_id=version.id,
                    assignment_id=assignment.id,
                    teacher_id=assignment.teacher_id,
                    stable_key=str(key_counter),
                    school_date=start.date(),
                    starts_at=start,
                    ends_at=start + timedelta(minutes=60),
                    room_id=room.id,
                    physical_minutes=60,
                    credit_minutes=60,
                    teaching_unit_key=f"A:{assignment.id}",
                )
            )
            key_counter += 1
    db_session.add_all(lesson_rows)
    await db_session.flush()

    first_module_by_subject = {sid: mods[0].id for sid, mods in modules_by_subject.items()}
    assignment_subject = {a.id: a.subject_id for a in assignments}
    offset_by_assignment: dict[int, int] = {}
    slice_rows: list[SchedulerLessonSliceV1] = []
    for lesson in lesson_rows:
        offset = offset_by_assignment.get(lesson.assignment_id, 0)
        offset_by_assignment[lesson.assignment_id] = offset + 60
        slice_rows.append(
            SchedulerLessonSliceV1(
                organization_id=org.id,
                school_year_id=year.id,
                lesson_id=lesson.id,
                module_id=first_module_by_subject[assignment_subject[lesson.assignment_id]],
                offset_minutes=offset,
                minutes=60,
            )
        )
    db_session.add_all(slice_rows)
    await db_session.commit()

    settle_now = FIRST_DAY + timedelta(days=40)
    statements: list[str] = []

    def count_sql(_conn, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", count_sql)
    started = perf_counter()
    try:
        result = await settle_past_lessons(db_session, org.id, year, settle_now)
        await db_session.commit()
    finally:
        elapsed = perf_counter() - started
        event.remove(engine, "before_cursor_execute", count_sql)

    selects = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
    print(
        f"\n[F1-R46] elapsed={elapsed:.3f}s total_sql={len(statements)} selects={len(selects)} "
        f"assignments={len(assignments)} lessons={result.lessons}"
    )
    assert result.lessons == 5400
    assert result.minutes == 5400 * 60
    assert result.warnings == ()
    assert elapsed < 30.0
    # Queries scale per assignment, never per lesson (far fewer selects than 5,400 lessons)
    assert len(selects) < len(lesson_rows)
    assert len(selects) <= len(assignments) * 20 + 20
