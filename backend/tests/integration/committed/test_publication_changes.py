"""Published lessons that change (W07) and debt deferred by published days (W22).

Integration proof: four published weeks stay identical after an unrelated availability
change; a published day swap lists its moved lessons; debt that only fits in published
days is deferred instead of refusing the whole school; a group lesson on a closed
published day is listed.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest
from manual_edit_support import NOW, after, seed_school
from sqlalchemy import select

from app import models
from app.scheduler.domain.candidate import SchedulingStrategy
from app.scheduler.domain.published_changes import (
    DAY_SWAP,
    DEFERRED_DEBT_MESSAGE,
    GROUP_ON_CLOSED_DAY,
)
from app.scheduler.infrastructure.models import (
    SchedulerGroupLessonV1,
    SchedulerLessonLogV1,
    SchedulerLessonV1,
    SchedulerProposalV1,
)
from app.scheduler.infrastructure.queries import current_proposal, proposal_diff
from app.scheduler.infrastructure.snapshot import SnapshotConfigurationError, load_snapshot
from tests._support.scheduler_v1 import run_job

pytestmark = pytest.mark.postgresql

RUN_AT = datetime(2026, 11, 9, 10, 0, tzinfo=UTC)


def _settings(
    organization_id: int,
    *,
    enabled: bool = True,
    window_days: int = 0,
) -> models.OrganizationSettings:
    return models.OrganizationSettings(
        organization_id=organization_id,
        school_start_date=date(2026, 9, 1),
        school_hard_end_date=date(2027, 7, 31),
        publish_by_periods_enabled=enabled,
        repair_stability_window_days=window_days,
    )


async def _published(school, published_until: date) -> None:
    await school.publish()
    school.seed.state.published_until = published_until
    school.seed.state.input_revision += 1
    school.seed.state.planning_revision += 1


async def test_f6_r03_unrelated_availability_change_leaves_published_weeks_identical(
    db_session, monkeypatch
):
    base = after(0)
    school = await seed_school(db_session, "r03", modules=(480,))
    for week in range(4):
        for offset in (0, 2):
            index = week * 2 + (offset // 2) + 1
            await school.lesson(index, base + timedelta(days=7 * week + offset), 9)
    published_until = base + timedelta(days=25)
    await _published(school, published_until)
    organization_id = school.seed.organization.id
    db_session.add(_settings(organization_id, enabled=True, window_days=0))

    # The change only blanks Friday 12:00, where no lesson is published.
    teacher = await db_session.get(models.Teacher, school.seed.assignment.teacher_id)
    teacher.availability_submitted = True
    timeslots = (
        await db_session.scalars(
            select(models.Timeslot)
            .where(models.Timeslot.organization_id == organization_id)
            .order_by(models.Timeslot.id)
        )
    ).all()
    for timeslot in timeslots:
        if timeslot.day_of_week == 4 and timeslot.start_time == time(12, 0):
            continue
        db_session.add(
            models.Availability(
                organization_id=organization_id,
                teacher_id=teacher.id,
                timeslot_id=timeslot.id,
                week=1,
                score=2,
            )
        )
    await db_session.commit()

    await run_job(db_session, monkeypatch, school.seed, key="r03", now=NOW)
    proposal = await current_proposal(db_session, organization_id)
    assert proposal is not None and proposal["status"] == "PENDING", proposal
    diff = await proposal_diff(db_session, organization_id, proposal["proposal_id"])
    assert diff["published_changes"] == []
    assert diff["deferred_published_debt"] == []
    version_id = await db_session.scalar(
        select(SchedulerProposalV1.version_id).where(
            SchedulerProposalV1.id == proposal["proposal_id"]
        )
    )

    async def published_rows(version: int) -> list[tuple]:
        result = await db_session.execute(
            select(
                SchedulerLessonV1.stable_key,
                SchedulerLessonV1.school_date,
                SchedulerLessonV1.starts_at,
                SchedulerLessonV1.room_id,
                SchedulerLessonV1.teacher_id,
                SchedulerLessonV1.assignment_id,
            )
            .where(
                SchedulerLessonV1.organization_id == organization_id,
                SchedulerLessonV1.version_id == version,
                SchedulerLessonV1.school_date <= published_until,
            )
            .order_by(
                SchedulerLessonV1.school_date,
                SchedulerLessonV1.starts_at,
                SchedulerLessonV1.stable_key,
            )
        )
        return [tuple(row) for row in result.all()]

    before = await published_rows(school.version.id)
    after_rows = await published_rows(version_id)
    assert len(before) == 8
    assert before == after_rows


async def test_f6_r31_day_swap_in_published_period_lists_day_swap_reason(db_session, monkeypatch):
    source = after(0)
    target = after(1)
    school = await seed_school(db_session, "r31", modules=(60,))
    await school.lesson(1, source, 9)
    await _published(school, after(7))
    organization_id = school.seed.organization.id
    db_session.add(_settings(organization_id, enabled=True, window_days=0))
    teacher = await db_session.get(models.Teacher, school.seed.assignment.teacher_id)
    db_session.add(
        models.SchoolRule(
            organization_id=organization_id,
            kind="SWAP_DAY",
            strength="HARD",
            target_count=1,
            params={"from_date": source.isoformat(), "to_date": target.isoformat()},
            targets=[
                models.SchoolRuleTarget(organization_id=organization_id, teacher_id=teacher.id)
            ],
        )
    )
    await db_session.commit()

    await run_job(db_session, monkeypatch, school.seed, key="r31", now=NOW)
    proposal = await current_proposal(db_session, organization_id)
    assert proposal is not None and proposal["status"] == "PENDING", proposal
    diff = await proposal_diff(db_session, organization_id, proposal["proposal_id"])
    changes = diff["published_changes"]
    assert changes
    assert all(
        row["reason_code"] == DAY_SWAP and row["reason_label"] == "Troca de dia" for row in changes
    )
    moved = next(row for row in changes if row["lesson_id"] == 1)
    assert moved["change_type"] == "MOVED"
    assert moved["before"]["date"] == source.isoformat()
    assert moved["after"]["date"] == target.isoformat()


async def _r42_school(db_session, prefix: str, *, enabled: bool, window_days: int):
    school = await seed_school(db_session, prefix, modules=(180,))
    first = await school.lesson(1, after(0), 9)
    await school.lesson(2, after(7), 9)
    await school.lesson(3, after(14), 9)
    await _published(school, after(25))
    organization_id = school.seed.organization.id
    old_debt = await school.debt("old_falta", minutes=60)
    await school.recover(first, old_debt)
    await school.miss(first)
    log = await db_session.scalar(
        select(SchedulerLessonLogV1).where(SchedulerLessonLogV1.lesson_id == first.id)
    )
    log.decision = "GAP"
    log.decided_at = NOW
    log.decided_by_membership_id = school.seed.membership.id
    await school.debt("lesson-occurrence:missed", minutes=60)
    db_session.add(_settings(organization_id, enabled=enabled, window_days=window_days))
    if not enabled:
        school.seed.state.published_until = None
    await db_session.commit()
    return school


async def test_f6_r42_debt_exceeding_published_period_defers_instead_of_refusing(
    db_session, monkeypatch
):
    school = await _r42_school(db_session, "r42_on", enabled=True, window_days=0)
    organization_id = school.seed.organization.id

    await run_job(db_session, monkeypatch, school.seed, key="r42-on", now=RUN_AT)
    proposal = await current_proposal(db_session, organization_id)
    assert proposal is not None and proposal["status"] == "PENDING", proposal
    diff = await proposal_diff(db_session, organization_id, proposal["proposal_id"])
    assert diff["deferred_published_debt"] == [
        {
            "class_id": school.seed.class_.id,
            "class_name": "A",
            "subject_id": school.seed.subject.id,
            "subject_name": "Subject",
            "minutes": 60,
            "message": DEFERRED_DEBT_MESSAGE,
        }
    ]
    assert DEFERRED_DEBT_MESSAGE == (
        "Recuperam-se depois do período publicado, com Criar aula, ou retirando semanas."
    )

    # Option off and a stability window that covers all three lessons: today's refusal.
    settings = await db_session.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == organization_id
        )
    )
    settings.publish_by_periods_enabled = False
    settings.repair_stability_window_days = 14
    school.seed.state.published_until = None
    await db_session.commit()

    with pytest.raises(SnapshotConfigurationError) as error:
        await load_snapshot(
            db_session,
            organization_id,
            strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
            now_utc=RUN_AT,
            school_year_id=school.seed.year.id,
        )
    assert error.value.code == "DEBT_EXCEEDS_RECOVERY_CAPACITY"


async def test_f6_r58_group_lesson_on_closed_published_day_appears_in_list(db_session, monkeypatch):
    school = await seed_school(db_session, "r58", modules=(60,))
    group_day = after(2)
    await _published(school, after(7))
    organization_id = school.seed.organization.id
    db_session.add(_settings(organization_id, enabled=True, window_days=0))
    group = models.StudentGroup(
        organization_id=organization_id,
        name="Grupo",
        teacher_id=school.seed.assignment.teacher_id,
        room_id=school.seed.room.id,
        weekly_minutes=60,
        lessons_per_day=1,
        class_count=1,
        starts_on=group_day,
        ends_on=group_day,
        classes=[
            models.StudentGroupClass(
                organization_id=organization_id,
                class_id=school.seed.class_.id,
                student_count=5,
                linked=False,
            )
        ],
    )
    db_session.add(group)
    await db_session.flush()
    start = datetime.combine(group_day, time(9), tzinfo=UTC)
    db_session.add(
        SchedulerGroupLessonV1(
            organization_id=organization_id,
            school_year_id=school.seed.year.id,
            version_id=school.version.id,
            group_id=group.id,
            stable_key="g-r58",
            teacher_id=school.seed.assignment.teacher_id,
            room_id=school.seed.room.id,
            starts_at=start,
            ends_at=start + timedelta(minutes=60),
        )
    )
    db_session.add(
        models.SchoolCalendarEvent(
            organization_id=organization_id,
            name="Feriado",
            start_date=group_day,
            end_date=group_day,
            event_type=models.CalendarEventType.national_holiday,
            source=models.CalendarEventSource.manual,
        )
    )
    await db_session.commit()

    await run_job(db_session, monkeypatch, school.seed, key="r58", now=NOW)
    proposal = await current_proposal(db_session, organization_id)
    assert proposal is not None and proposal["status"] == "PENDING", proposal
    diff = await proposal_diff(db_session, organization_id, proposal["proposal_id"])
    group_changes = [row for row in diff["published_changes"] if row.get("group_id") == group.id]
    assert len(group_changes) == 1
    row = group_changes[0]
    assert row["change_type"] == GROUP_ON_CLOSED_DAY
    assert row["reason_code"] == GROUP_ON_CLOSED_DAY
    assert row["reason_label"] == "Continua marcada num dia fechado"
    assert row["group_name"] == group.name
    assert row["before"]["date"] == group_day.isoformat()
