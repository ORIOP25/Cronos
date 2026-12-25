"""S22: the group lessons that the engine chooses, from generation to the next update."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy import select

from app import models
from app.scheduler.domain.candidate import SchedulingStrategy
from app.scheduler.infrastructure import proposals
from app.scheduler.infrastructure.models import (
    SchedulerGroupLessonV1,
    SchedulerProposalV1,
)
from app.scheduler.infrastructure.queries import current_proposal, proposal_diff
from app.scheduler.infrastructure.snapshot import load_snapshot
from tests._support.db_fixtures import create_teacher_profile
from tests._support.scheduler_v1 import MOMENT, V1Seed, run_job, seed_generatable_school

pytestmark = pytest.mark.postgresql

# The school year starts on 1 September: this day has no lesson that can become past.
BEFORE_THE_YEAR = MOMENT - timedelta(days=1)
UPDATE_AT = datetime(2026, 9, 28, 7, 0, tzinfo=UTC)


async def _room(db_session, seed: V1Seed, name: str) -> models.Room:
    room = models.Room(
        name=name,
        capacity=25,
        organization_id=seed.organization.id,
        room_type_id=seed.room.room_type_id,
    )
    db_session.add(room)
    await db_session.flush()
    return room


async def _school(db_session, suffix: str) -> tuple[V1Seed, dict[str, models.StudentGroup]]:
    """Class A, one group inside the subject's hours and one group of its own."""
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id=f"s22g_{suffix}",
        clerk_org_id=f"s22g_org_{suffix}",
        module_minutes=1000,
        preferred_end_date=date(2026, 12, 18),
    )
    organization_id = seed.organization.id
    db_session.add_all(
        models.Timeslot(
            organization_id=organization_id,
            day_of_week=weekday,
            start_time=time(hour),
            end_time=time(hour, 50),
        )
        for weekday in range(4)
        for hour in (9, 10, 11)
        if (weekday, hour) not in ((0, 9), (1, 9))
    )
    groups = {}
    for name, linked in (("linked", True), ("own", False)):
        teacher = await create_teacher_profile(
            db_session, organization_id=organization_id, name=f"{name} {suffix}"
        )
        room = await _room(db_session, seed, f"Sala {name}")
        groups[name] = models.StudentGroup(
            organization_id=organization_id,
            name=name,
            subject_id=seed.subject.id if linked else None,
            teacher_id=teacher.id,
            room_id=room.id,
            weekly_minutes=50,
            lessons_per_day=1,
            class_count=1,
            ends_on=date(2026, 10, 30),
            classes=[
                models.StudentGroupClass(
                    organization_id=organization_id,
                    class_id=seed.class_.id,
                    student_count=5,
                    linked=linked,
                )
            ],
        )
        db_session.add(groups[name])
    await db_session.commit()
    return seed, groups


async def _rows(db_session, seed: V1Seed, version_id: int) -> set[tuple]:
    """``(group, start, teacher, room)`` of the group lessons of one version."""
    lesson = SchedulerGroupLessonV1
    rows = (
        await db_session.execute(
            select(lesson.group_id, lesson.starts_at, lesson.teacher_id, lesson.room_id).where(
                lesson.organization_id == seed.organization.id,
                lesson.version_id == version_id,
            )
        )
    ).all()
    found = {tuple(row) for row in rows}
    assert len({row[:2] for row in found}) == len(rows), "a group lesson is duplicated"
    return found


async def _protected_until(db_session, seed) -> date:
    """The last day of the stability window of an update at UPDATE_AT."""
    bundle = await load_snapshot(
        db_session,
        seed.organization.id,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        now_utc=UPDATE_AT,
        school_year_id=seed.year.id,
    )
    return max(bundle.snapshot.protected_dates)


async def _generate(db_session, monkeypatch, seed, *, key, now) -> dict:
    await run_job(db_session, monkeypatch, seed, key=f"{key}:{seed.organization.id}", now=now)
    proposal = await current_proposal(db_session, seed.organization.id)
    assert proposal is not None and proposal["status"] == "PENDING", proposal
    proposal["version_id"] = await db_session.scalar(
        select(SchedulerProposalV1.version_id).where(
            SchedulerProposalV1.organization_id == seed.organization.id,
            SchedulerProposalV1.id == proposal["proposal_id"],
        )
    )
    return proposal


async def _approve(db_session, seed, proposal_id: int, now: datetime) -> int:
    result = await proposals.approve_proposal(
        db_session,
        organization_id=seed.organization.id,
        proposal_id=proposal_id,
        decided_by_membership_id=seed.membership.id,
        now_utc=now,
    )
    return result.active_version_id


async def _publish(db_session, monkeypatch, seed) -> tuple[int, set[tuple]]:
    proposal = await _generate(db_session, monkeypatch, seed, key="first", now=BEFORE_THE_YEAR)
    generated = await _rows(db_session, seed, proposal["version_id"])
    hours_later = BEFORE_THE_YEAR + timedelta(hours=5)
    version_id = await _approve(db_session, seed, proposal["proposal_id"], hours_later)
    assert await _rows(db_session, seed, version_id) == generated
    return version_id, generated


@pytest.mark.parametrize("change", ["room", "teacher", "ended", "archived_room"])
async def test_an_update_keeps_what_was_given_of_a_group(db_session, monkeypatch, change):
    seed, groups = await _school(db_session, change)
    version_id, published = await _publish(db_session, monkeypatch, seed)
    group = groups["own"]
    group_id, old_teacher, old_room = group.id, group.teacher_id, group.room_id
    assert {row[0] for row in published} == {group_id, groups["linked"].id}

    new_teacher, new_room = old_teacher, old_room
    if change == "room":
        new_room = group.room_id = (await _room(db_session, seed, "Sala nova")).id
    elif change == "teacher":
        other = await create_teacher_profile(
            db_session, organization_id=seed.organization.id, name=f"Novo {change}"
        )
        new_teacher = group.teacher_id = other.id
    elif change == "ended":
        group.ends_on = date(2026, 9, 18)
    else:
        # Both groups now need confirmation: the school has no group left to plan.
        for row in groups.values():
            (await db_session.get(models.Room, row.room_id)).is_archived = True
    seed.state.input_revision += 1
    await db_session.commit()

    proposal = await _generate(db_session, monkeypatch, seed, key="update", now=UPDATE_AT)
    diff = await proposal_diff(db_session, seed.organization.id, proposal["proposal_id"])
    assert diff["counts"]["group_changes"] == len(diff["groups"])
    changes = {(row["change_type"], row["group_id"], row["group_name"]) for row in diff["groups"]}
    if change == "archived_room":
        assert changes == {("REMOVED", row.id, row.name) for row in groups.values()}
    else:
        # The list compares times and rooms: another teacher alone is not in it.
        kinds = {"room": "ROOM_CHANGED", "teacher": None, "ended": "REMOVED"}
        kind = kinds[change]
        assert changes == ({(kind, group_id, "own")} if kind else set())
    generated = await _rows(db_session, seed, proposal["version_id"])
    new_version = await _approve(
        db_session, seed, proposal["proposal_id"], UPDATE_AT + timedelta(hours=5)
    )

    updated = await _rows(db_session, seed, new_version)
    frozen_until = await _protected_until(db_session, seed)
    assert updated == generated
    assert await _rows(db_session, seed, version_id) == published
    frozen = {row for row in published if row[1].date() <= frozen_until}
    assert frozen and frozen <= updated
    mine = {row for row in updated if row[0] == group_id}
    given = {row for row in published if row[0] == group_id and row[1] <= UPDATE_AT}
    assert given <= mine
    if change in ("ended", "archived_room"):
        assert not {row for row in mine if row[1].date() > frozen_until}
    else:
        # Every lesson keeps its hour; only the ones still open take the new resource.
        assert {row[1] for row in mine} == {row[1] for row in published if row[0] == group_id}
        assert {row[2:] for row in mine - frozen} == {(new_teacher, new_room)}
    others = {row for row in updated if row[0] != group_id}
    if change == "archived_room":
        assert others == {row for row in frozen if row[0] != group_id}
    else:
        assert others == {row for row in published if row[0] != group_id}


async def test_an_approval_after_lessons_passed_is_refused_as_for_any_school(
    db_session, monkeypatch
):
    seed, _groups = await _school(db_session, "days_later")
    proposal = await _generate(db_session, monkeypatch, seed, key="first", now=BEFORE_THE_YEAR)
    generated = await _rows(db_session, seed, proposal["version_id"])

    with pytest.raises(proposals.ProposalConflict) as refused:
        await _approve(
            db_session, seed, proposal["proposal_id"], datetime(2026, 9, 16, 12, 0, tzinfo=UTC)
        )

    # Ordinary lessons of the first two weeks are past: the only reason given.
    assert set(refused.value.context["violations"]) == {"EDITABLE_WINDOW_VIOLATION"}
    assert await _rows(db_session, seed, proposal["version_id"]) == generated
