"""Moving a published lesson by hand, and undoing it (F5-R11 to R13, R27, R28, R32, R33)."""

from __future__ import annotations

import asyncio

import pytest
from manual_edit_support import (
    MONDAY,
    NOW,
    URL,
    after,
    frozen_clock,  # noqa: F401
    seed_school,
    shown,
    slot,
)
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from app import schemas
from app.core.exceptions import AppError
from app.db.tenant import set_async_tenant_context
from app.scheduler.infrastructure import manual_edit
from app.scheduler.infrastructure.models import SchedulerLessonLogV1, SchedulerVersionV1
from app.scheduler.infrastructure.operations import (
    OperationsError,
    lock_school_year_state,
    record_lesson_log,
)
from app.scheduler.infrastructure.proposals import ProposalConflict, approve_proposal
from app.scheduler.infrastructure.queries import current_proposal
from tests._support.db_fixtures import RuntimeTestingSessionLocal
from tests._support.scheduler_v1 import run_generation, run_job

pytestmark = pytest.mark.postgresql


async def test_a_move_changes_the_hour_the_modules_and_the_history(db_session, async_client):
    school = await seed_school(db_session, "move", modules=(60, 120))
    (m1, _), (m2, _) = school.modules[school.seed.assignment.id]
    first = await school.lesson(1, MONDAY, 9)
    await school.lesson(2, after(1), 9)
    await school.lesson(3, after(2), 9)
    await school.publish()
    unplaced = await school.unplaced()
    revision = school.seed.state.planning_revision

    response = await async_client.post(
        f"{URL}/move",
        json=shown(first, **slot(after(3), 10, school.seed.room.id)),
        headers=school.headers,
    )

    assert response.status_code == 200, response.text
    assert response.json()["lesson"]["date"] == after(3).isoformat()
    timetable = await school.timetable()
    assert timetable["1"][:3] == (after(3), 10, school.seed.room.id)
    # The first lesson now is the last one: the modules follow the calendar (F5-I09).
    assert timetable["2"][4] == [(m1, 0, 60)]
    assert timetable["3"][4] == [(m2, 0, 60)]
    assert timetable["1"][4] == [(m2, 60, 60)]
    assert await school.unplaced() == unplaced
    [event] = await school.events()
    assert (event.entity_id, event.operation.value) == ("1", "UPDATE")
    assert event.before_metadata_json["school_date"] == MONDAY.isoformat()
    assert event.after_metadata_json["school_date"] == after(3).isoformat()
    assert event.metadata_json == {"version_id": school.version.id}
    assert event.changed_by_membership_id == school.seed.membership.id
    await db_session.refresh(school.seed.state)
    assert school.seed.state.planning_revision == revision + 1


async def test_an_impossible_place_changes_nothing_and_says_why(db_session, async_client):
    school = await seed_school(db_session, "refused")
    other = await school.subject("Outra")
    first = await school.lesson(1, MONDAY, 9)
    await school.lesson(2, after(1), 9, assignment=other)
    await school.publish()
    before = await school.timetable()

    busy = await async_client.post(
        f"{URL}/move",
        json=shown(first, **slot(after(1), 9, school.seed.room.id)),
        headers=school.headers,
    )
    outside = await async_client.post(
        f"{URL}/move",
        json=shown(first, **slot(after(5), 9, school.seed.room.id)),
        headers=school.headers,
    )
    same = await async_client.post(
        f"{URL}/move",
        json=shown(first, **slot(MONDAY, 9, school.seed.room.id)),
        headers=school.headers,
    )

    assert (busy.status_code, busy.json()["detail"]["code"]) == (409, "lesson_edit_refused")
    assert "CLASS_BUSY" in busy.json()["detail"]["context"]["reasons"]
    assert outside.json()["detail"]["context"]["reasons"] == ["OUT_OF_CALENDAR"]
    assert same.status_code == 422
    assert await school.timetable() == before
    assert await school.events() == []


async def test_f5_r11_undo_puts_the_lesson_back_and_keeps_both_edits(db_session, async_client):
    school = await seed_school(db_session, "undo", modules=(60, 120))
    first = await school.lesson(1, MONDAY, 9)
    await school.lesson(2, after(1), 9)
    await school.publish()
    before = await school.timetable()
    moved = await async_client.post(
        f"{URL}/move",
        json=shown(first, **slot(after(3), 10, school.seed.room.id)),
        headers=school.headers,
    )

    undone = await async_client.post(
        f"{URL}/{moved.json()['edit_id']}/undo", headers=school.headers
    )

    assert undone.status_code == 200, undone.text
    assert await school.timetable() == before
    history = (await async_client.get(URL, headers=school.headers)).json()
    assert [row["action"] for row in history] == ["MOVE", "MOVE"]
    assert history[0]["undoes"] == history[1]["id"] == moved.json()["edit_id"]
    assert [row["can_undo"] for row in history] == [True, False]
    assert history[0]["after"]["date"] == MONDAY.isoformat()
    assert history[0]["changed_by"]
    # An edit that is not the last one of its lesson has nothing to undo.
    again = await async_client.post(f"{URL}/{moved.json()['edit_id']}/undo", headers=school.headers)
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "lesson_edit_not_last")


async def test_f5_r32_a_late_undo_is_refused_with_the_reason(db_session, async_client):
    school = await seed_school(db_session, "late")
    other = await school.subject("Outra")
    first = await school.lesson(1, MONDAY, 9)
    second = await school.lesson(2, after(1), 9, assignment=other)
    await school.publish()
    room = school.seed.room.id
    moved = await async_client.post(
        f"{URL}/move", json=shown(first, **slot(after(3), 10, room)), headers=school.headers
    )
    await async_client.post(
        f"{URL}/move", json=shown(second, **slot(MONDAY, 9, room)), headers=school.headers
    )
    before = await school.timetable()

    undone = await async_client.post(
        f"{URL}/{moved.json()['edit_id']}/undo", headers=school.headers
    )

    assert undone.status_code == 409
    assert "CLASS_BUSY" in undone.json()["detail"]["context"]["reasons"]
    assert await school.timetable() == before


async def in_own_session(school, payload: dict) -> str:
    """One person's move, in a connection of its own: ``moved`` or the reason."""
    async with RuntimeTestingSessionLocal() as session:
        await set_async_tenant_context(session, school.seed.organization.id)
        try:
            await manual_edit.move_lesson(
                session,
                school.seed.organization.id,
                schemas.LessonMoveRequest(**payload),
                membership_id=school.seed.membership.id,
                now_utc=NOW,
            )
        except AppError as exc:
            return exc.code
        return "moved"


async def test_f5_r12_two_people_want_the_same_room_and_hour(db_session):
    school = await seed_school(db_session, "race")
    other = await school.subject("Outra")
    first = await school.lesson(1, MONDAY, 9)
    second = await school.lesson(2, after(1), 9, assignment=other)
    await school.publish()
    target = slot(after(3), 10, school.seed.room.id)

    answers = await asyncio.gather(
        *(in_own_session(school, shown(row, **target)) for row in (first, second))
    )

    assert sorted(answers) == ["lesson_edit_refused", "moved"]
    assert len(await school.events()) == 1
    hours = [row[:2] for row in (await school.timetable()).values()]
    assert hours.count((after(3), 10)) == 1


async def test_a_lesson_that_changed_meanwhile_answers_where_it_is(db_session, async_client):
    school = await seed_school(db_session, "stale")
    first = await school.lesson(1, MONDAY, 9)
    await school.publish()
    old = shown(first)
    room = school.seed.room.id
    await async_client.post(
        f"{URL}/move", json={**old, **slot(after(3), 10, room)}, headers=school.headers
    )

    response = await async_client.post(
        f"{URL}/move", json={**old, **slot(after(4), 10, room)}, headers=school.headers
    )

    assert (response.status_code, response.json()["detail"]["code"]) == (409, "lesson_changed")
    assert response.json()["detail"]["context"]["current"]["date"] == after(3).isoformat()


@pytest.mark.parametrize("status", ["REVOKED", "OCCURRENCE", "COMPLETED"])
async def test_f5_r28_a_lesson_with_any_record_stays(db_session, async_client, status):
    school = await seed_school(db_session, f"log{status.lower()}")
    first = await school.lesson(1, MONDAY, 9)
    db_session.add(
        SchedulerLessonLogV1(
            organization_id=school.seed.organization.id,
            school_year_id=school.seed.year.id,
            lesson_id=first.id,
            status=status,
            logged_by_membership_id=school.seed.membership.id,
            logged_at=NOW,
            created_at=NOW,
            updated_at=NOW,
        )
    )
    await school.publish()
    before = await school.timetable()

    move = await async_client.post(
        f"{URL}/move",
        json=shown(first, **slot(after(3), 10, school.seed.room.id)),
        headers=school.headers,
    )
    remove = await async_client.post(f"{URL}/remove", json=shown(first), headers=school.headers)
    places = await async_client.get(
        f"{URL}/places",
        params={"lesson_id": first.id, "week_start": MONDAY.isoformat()},
        headers=school.headers,
    )

    for response in (move, remove):
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["context"] == {"lock": "RECORDED"}
    assert (places.json()["lock"], places.json()["places"]) == ("RECORDED", [])
    assert await school.timetable() == before


async def test_a_lesson_that_started_and_one_of_a_former_teacher_stay(db_session, async_client):
    school = await seed_school(db_session, "locks")
    started = await school.lesson(1, after(-14), 9)
    ahead = await school.lesson(2, MONDAY, 9)
    other = await school.subject("Outra")
    await school.publish()
    room = school.seed.room.id

    past = await async_client.post(
        f"{URL}/move", json=shown(started, **slot(after(3), 10, room)), headers=school.headers
    )
    # The school gave the subject to another teacher and did not generate again.
    school.seed.assignment.teacher_id = other.teacher_id
    await db_session.commit()
    former = await async_client.post(
        f"{URL}/move", json=shown(ahead, **slot(after(3), 10, room)), headers=school.headers
    )

    assert past.json()["detail"]["context"] == {"lock": "STARTED"}
    assert former.json()["detail"]["context"] == {"lock": "OUTDATED"}


async def test_f5_r27_the_next_generation_keeps_the_new_hour(db_session, async_client, monkeypatch):
    """Tomorrow is inside the stability window: a person may move it, the solver may not."""
    school = await seed_school(db_session, "window", modules=(120,))
    first = await school.lesson(1, after(-6), 9)
    await school.lesson(2, MONDAY, 9)
    await school.publish()
    response = await async_client.post(
        f"{URL}/move",
        json=shown(first, **slot(after(-5), 11, school.seed.room.id)),
        headers=school.headers,
    )
    assert response.status_code == 200, response.text
    await db_session.commit()

    await run_generation(db_session, monkeypatch, school.seed, key="after-the-move", now=NOW)

    school.version = await db_session.get(
        type(school.version), int(school.seed.state.active_schedule_version_id)
    )
    assert (await school.timetable())["1"][:3] == (after(-5), 11, school.seed.room.id)


async def test_f5_r13_an_edit_and_an_approval_never_mix(db_session, monkeypatch):
    school = await seed_school(db_session, "approve", modules=(180,))
    first = await school.lesson(1, MONDAY, 9)
    await school.lesson(2, after(1), 9)
    await school.publish()
    await run_job(db_session, monkeypatch, school.seed, key="pending", now=NOW)
    proposal = await current_proposal(db_session, school.seed.organization.id)
    await db_session.commit()

    async def approve():
        try:
            return await approve_proposal(
                db_session,
                organization_id=school.seed.organization.id,
                proposal_id=proposal["proposal_id"],
                decided_by_membership_id=school.seed.membership.id,
                now_utc=NOW,
            )
        except ProposalConflict as exc:
            return exc.code

    payload = shown(first, **slot(after(3), 10, school.seed.room.id))
    approved, moved = await asyncio.gather(approve(), in_own_session(school, payload))

    await db_session.refresh(school.seed.state)
    active = int(school.seed.state.active_schedule_version_id)
    old = await school.timetable()
    if moved == "moved":
        assert approved == "proposal_stale"
        assert (active, old["1"][:2]) == (school.version.id, (after(3), 10))
    else:
        assert moved == "lesson_changed"
        assert active != school.version.id
        assert old["1"][:2] == (MONDAY, 9)
        assert await school.events() == []


async def until_waiting(db_session, count: int) -> None:
    """Until ``count`` connections wait for a lock."""
    waiting = text("SELECT count(DISTINCT pid) FROM pg_locks WHERE NOT granted")
    async with asyncio.timeout(20):
        while (await db_session.scalar(waiting)) < count:
            await db_session.commit()
            await asyncio.sleep(0.05)
    await db_session.commit()


@pytest.mark.parametrize("edit", ["move", "remove"])
async def test_an_absence_that_waited_for_an_edit_does_not_land_on_another_lesson(db_session, edit):
    school = await seed_school(db_session, f"wait{edit}")
    lesson = await school.lesson(1, MONDAY, 9)
    await school.publish()
    org, member, lesson_id = school.seed.organization.id, school.seed.membership.id, lesson.id
    moving = shown(lesson, **slot(after(3), 10, school.seed.room.id))
    removing = schemas.LessonShown(**shown(lesson))
    year_id = school.seed.year.id

    async def remove():
        async with RuntimeTestingSessionLocal() as session:
            await set_async_tenant_context(session, org)
            await manual_edit.remove_lesson(
                session, org, removing, membership_id=member, now_utc=NOW
            )

    async def absence():
        async with RuntimeTestingSessionLocal() as session:
            await set_async_tenant_context(session, org)
            await record_lesson_log(
                session,
                org,
                membership_id=member,
                lesson_id=lesson_id,
                status="OCCURRENCE",
                summary=None,
                notes="falta",
                now_utc=NOW,
            )
            await session.commit()

    async with RuntimeTestingSessionLocal() as holder:
        await set_async_tenant_context(holder, org)
        await lock_school_year_state(holder, org, year_id)
        first = asyncio.create_task(in_own_session(school, moving) if edit == "move" else remove())
        await until_waiting(db_session, 1)
        second = asyncio.create_task(absence())
        await until_waiting(db_session, 2)
        await holder.rollback()
    await first

    with pytest.raises(OperationsError) as refused:
        await second
    assert (refused.value.code, refused.value.status_code) == ("lesson_changed", 409)


async def test_an_edit_that_waits_does_not_stop_a_generation_from_saving(db_session):
    """Saving a version points to the year, which the waiting edit already holds."""
    school = await seed_school(db_session, "saving")
    lesson = await school.lesson(1, MONDAY, 9)
    await school.publish()
    org, year_id = school.seed.organization.id, school.seed.year.id
    payload = shown(lesson, **slot(after(3), 10, school.seed.room.id))
    async with RuntimeTestingSessionLocal() as saving:
        await set_async_tenant_context(saving, org)
        await lock_school_year_state(saving, org, year_id)
        edit = asyncio.create_task(in_own_session(school, payload))
        await until_waiting(db_session, 1)
        saving.add(
            SchedulerVersionV1(
                organization_id=org,
                school_year_id=year_id,
                origin="job:1",
                status="CANDIDATE",
                snapshot_digest="b" * 64,
                created_at=NOW,
            )
        )
        await saving.commit()

    assert await edit == "moved"


async def test_f5_r33_the_teacher_and_the_credit_of_a_published_lesson_never_change(
    db_session, runtime_db_session
):
    school = await seed_school(db_session, "grant")
    lesson = await school.lesson(1, MONDAY, 9)
    await school.publish()
    for column in ("teacher_id", "credit_minutes", "assignment_id", "stable_key"):
        await set_async_tenant_context(runtime_db_session, school.seed.organization.id)
        with pytest.raises(ProgrammingError, match="permission denied"):
            await runtime_db_session.execute(
                text(f"UPDATE scheduler_lesson_v1 SET {column} = {column} WHERE id = :id"),
                {"id": lesson.id},
            )
        await runtime_db_session.rollback()
    await set_async_tenant_context(runtime_db_session, school.seed.organization.id)
    moved = await runtime_db_session.execute(
        text("UPDATE scheduler_lesson_v1 SET room_id = room_id WHERE id = :id"), {"id": lesson.id}
    )
    assert moved.rowcount == 1


async def test_the_edits_of_another_version_are_not_in_the_history(db_session, async_client):
    school = await seed_school(db_session, "older")
    first = await school.lesson(1, MONDAY, 9)
    await school.publish()
    moved = await async_client.post(
        f"{URL}/move",
        json=shown(first, **slot(after(3), 10, school.seed.room.id)),
        headers=school.headers,
    )
    [event] = await school.events()
    event.metadata_json = {"version_id": school.version.id + 1000}
    await db_session.commit()

    history = await async_client.get(URL, headers=school.headers)
    undone = await async_client.post(
        f"{URL}/{moved.json()['edit_id']}/undo", headers=school.headers
    )

    assert history.json() == []
    assert undone.json()["detail"]["code"] == "lesson_edit_not_last"
