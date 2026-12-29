"""Creating and removing a lesson by hand (F5-R08 to R10, R21, R30, R31, R34)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from time import perf_counter

import pytest
from joint_lesson_support import link_id
from manual_edit_support import (
    MONDAY,
    NOW,
    URL,
    after,
    frozen_clock,  # noqa: F401
    second_class,
    seed_school,
    shown,
    slot,
)
from sqlalchemy import event, func, select

from app import models
from app.scheduler.infrastructure.models import (
    CurricularDebtRevision,
    CurricularExecutionCredit,
    SchedulerLessonLogV1,
    SchedulerLessonV1,
    SchedulerVersionV1,
)
from app.scheduler.infrastructure.planned_credit import settle_past_lessons
from app.scheduler.infrastructure.proposals import ProposalConflict, approve_proposal
from app.scheduler.infrastructure.queries import current_proposal
from tests._support.scheduler_v1 import run_generation, run_job

pytestmark = pytest.mark.postgresql


def creation(assignment, day: date, hour: int, room_id: int) -> dict:
    return {"assignment_id": assignment.id, **slot(day, hour, room_id)}


async def test_f5_r10_removing_gives_the_modules_out_again(db_session, async_client):
    school = await seed_school(db_session, "remove", modules=(60, 120))
    (m1, _), (m2, _) = school.modules[school.seed.assignment.id]
    past = await school.lesson(1, after(-14), 9)
    first = await school.lesson(2, MONDAY, 9)
    await school.lesson(3, after(1), 9)
    await school.publish()
    unit = school.seed.assignment.id
    # The past lesson gave all of M1; the first of M2 goes away.
    before = await school.timetable()

    response = await async_client.post(f"{URL}/remove", json=shown(first), headers=school.headers)

    assert response.status_code == 200, response.text
    assert response.json()["lesson"] is None
    timetable = await school.timetable()
    assert set(timetable) == {"1", "3"}
    assert timetable["1"] == before["1"]
    assert timetable["3"][4] == [(m2, 0, 60)]
    assert await school.unplaced() == {(unit, m2): (60, "REMOVED_BY_HAND")}
    [event] = await school.events()
    assert (event.operation.value, event.after_metadata_json) == ("DELETE", None)
    assert past.id and m1


async def test_f5_r10_the_next_lessons_take_the_module_of_the_removed_one(db_session, async_client):
    school = await seed_school(db_session, "inherit", modules=(60, 120))
    (m1, _), (m2, _) = school.modules[school.seed.assignment.id]
    first = await school.lesson(1, MONDAY, 9)
    await school.lesson(2, after(1), 9)
    await school.lesson(3, after(2), 9)
    await school.publish()
    before = await school.timetable()

    removed = await async_client.post(f"{URL}/remove", json=shown(first), headers=school.headers)

    timetable = await school.timetable()
    assert [timetable[key][4] for key in ("2", "3")] == [[(m1, 0, 60)], [(m2, 0, 60)]]
    undone = await async_client.post(
        f"{URL}/{removed.json()['edit_id']}/undo", headers=school.headers
    )
    assert undone.status_code == 200, undone.text
    assert await school.timetable() == before
    assert await school.unplaced() == {}
    history = (await async_client.get(URL, headers=school.headers)).json()
    assert [row["action"] for row in history] == ["CREATE", "REMOVE"]


async def test_f5_r08_the_next_generation_places_the_removed_hour_again(
    db_session, async_client, monkeypatch
):
    school = await seed_school(db_session, "again", modules=(120,))
    await school.lesson(1, MONDAY, 9)
    second = await school.lesson(2, after(21), 9)
    await school.publish()
    response = await async_client.post(f"{URL}/remove", json=shown(second), headers=school.headers)
    assert response.status_code == 200, response.text
    await db_session.commit()

    await run_generation(db_session, monkeypatch, school.seed, key="after-removal", now=NOW)

    school.version = await db_session.get(
        SchedulerVersionV1, int(school.seed.state.active_schedule_version_id)
    )
    assert len(await school.timetable()) == 2
    assert await school.unplaced() == {}


async def test_an_empty_hour_offers_the_subjects_with_hours_left(db_session, async_client):
    school = await seed_school(db_session, "offers")
    full = await school.subject("Completa", modules=(60,))
    busy = await school.subject("Ocupada", modules=(120,))
    class_b, _first, _link = await second_class(school, minutes=240)
    elsewhere = await school.subject(
        "Noutra turma", class_id=class_b.id, teacher_id=busy.teacher_id
    )
    room = await school.room("Dois")
    await school.lesson(1, MONDAY, 9, assignment=full)
    await school.lesson(2, after(1), 9, assignment=elsewhere, room=room)
    await school.publish()

    response = await async_client.get(
        f"{URL}/offers",
        params={
            "class_id": school.seed.class_.id,
            "date": after(1).isoformat(),
            "start_time": "09:00",
            "end_time": "10:00",
        },
        headers=school.headers,
    )

    assert response.status_code == 200, response.text
    offers = response.json()
    assert [(row["subject_name"], row["reasons"]) for row in offers] == [
        ("Subject", []),
        ("Ocupada", ["TEACHER_BUSY"]),
    ]
    assert (offers[0]["missing_minutes"], offers[0]["credit_minutes"]) == (240, 60)
    assert offers[0]["assignment_id"] == school.seed.assignment.id
    # The direct request for the subject without hours left is refused too (F5-R09).
    refused = await async_client.post(
        f"{URL}/create",
        json=creation(full, after(1), 9, school.seed.room.id),
        headers=school.headers,
    )
    assert refused.json()["detail"]["context"]["reasons"] == ["NO_HOURS_LEFT"]


async def test_creating_takes_the_hours_from_the_unplaced_and_undo_gives_them_back(
    db_session, async_client
):
    school = await seed_school(db_session, "create", modules=(60, 120))
    (m1, _), (m2, _) = school.modules[school.seed.assignment.id]
    unit = school.seed.assignment
    await school.lesson(1, MONDAY, 9)
    await school.publish()
    before = (await school.timetable(), await school.unplaced())
    assert before[1] == {(unit.id, m2): (120, "INSUFFICIENT_CLASS_TIME")}

    created = await async_client.post(
        f"{URL}/create",
        json=creation(unit, after(1), 9, school.seed.room.id),
        headers=school.headers,
    )

    assert created.status_code == 201, created.text
    assert created.json()["lesson"]["credit_minutes"] == 60
    timetable = await school.timetable()
    assert timetable["2"] == (after(1), 9, school.seed.room.id, (unit.id,), [(m2, 0, 60)])
    assert await school.unplaced() == {(unit.id, m2): (60, "INSUFFICIENT_CLASS_TIME")}
    undone = await async_client.post(
        f"{URL}/{created.json()['edit_id']}/undo", headers=school.headers
    )
    assert undone.status_code == 200, undone.text
    assert (await school.timetable(), await school.unplaced()) == before
    assert m1


async def test_f5_r34_the_last_hours_make_a_partial_lesson_at_the_end(db_session, async_client):
    school = await seed_school(db_session, "partial", modules=(90,))
    unit = school.seed.assignment
    await school.lesson(1, after(1), 9)
    await school.publish()

    early = await async_client.post(
        f"{URL}/create",
        json=creation(unit, MONDAY, 9, school.seed.room.id),
        headers=school.headers,
    )
    last = await async_client.post(
        f"{URL}/create",
        json=creation(unit, after(2), 9, school.seed.room.id),
        headers=school.headers,
    )

    assert early.json()["detail"]["context"]["reasons"] == ["MODULE_ORDER"]
    assert last.status_code == 201, last.text
    assert last.json()["lesson"]["credit_minutes"] == 30
    assert await school.unplaced() == {}


async def test_a_new_lesson_never_takes_the_key_of_a_removed_one(db_session, async_client):
    school = await seed_school(db_session, "keys")
    unit, room = school.seed.assignment, school.seed.room.id
    await school.lesson(1, MONDAY, 9)
    last = await school.lesson(2, after(1), 9)
    await school.publish()
    removed = await async_client.post(f"{URL}/remove", json=shown(last), headers=school.headers)
    await async_client.post(
        f"{URL}/create", json=creation(unit, after(2), 9, room), headers=school.headers
    )

    undone = await async_client.post(
        f"{URL}/{removed.json()['edit_id']}/undo", headers=school.headers
    )

    assert undone.status_code == 200, undone.text
    assert {key: row[0] for key, row in (await school.timetable()).items()} == {
        "1": MONDAY,
        "2": after(1),
        "3": after(2),
    }


async def test_a_joint_lesson_changes_in_every_class(db_session, async_client):
    school = await seed_school(db_session, "joint")
    seed = school.seed
    class_b, assignment_b, link_b = await second_class(school, minutes=240)
    other = await school.subject("Só da B", class_id=class_b.id)
    group = models.JointLessonGroup(
        organization_id=seed.organization.id, subject_id=seed.subject.id
    )
    db_session.add(group)
    await db_session.flush()
    first_link = await link_id(db_session, seed, seed.class_.id)
    for link in (first_link, link_b.id):
        await db_session.execute(
            models.joint_lesson_group_member.insert().values(
                organization_id=seed.organization.id,
                group_id=group.id,
                class_subject_link_id=link,
            )
        )
    await db_session.execute(
        models.joint_lesson_group_module.insert().values(
            organization_id=seed.organization.id, group_id=group.id, module_id=seed.module.id
        )
    )
    large = await school.room("Grande")
    large.capacity = 60
    rows = [
        await school.lesson(1, MONDAY, 9, assignment=owner, room=large)
        for owner in (seed.assignment, assignment_b)
    ]
    for row in rows:
        row.teaching_unit_key = f"J:{group.id}"
    await school.lesson(2, after(1), 9, assignment=other)
    await school.publish()
    both = (seed.assignment.id, assignment_b.id)

    busy = await async_client.post(
        f"{URL}/move", json=shown(rows[1], **slot(after(1), 9, large.id)), headers=school.headers
    )
    moved = await async_client.post(
        f"{URL}/move", json=shown(rows[1], **slot(after(2), 10, large.id)), headers=school.headers
    )

    assert busy.json()["detail"]["context"]["reasons"][0] == "CLASS_BUSY"
    assert moved.status_code == 200, moved.text
    assert moved.json()["lesson"]["class_names"] == ["A", "B"]
    assert (await school.timetable())["1"][:4] == (after(2), 10, large.id, both)
    await db_session.refresh(rows[0])
    unplaced = await school.unplaced()
    removed = await async_client.post(f"{URL}/remove", json=shown(rows[0]), headers=school.headers)
    assert removed.status_code == 200, removed.text
    assert "1" not in await school.timetable()
    after_removal = await school.unplaced()
    for owner in both:
        key = (owner, seed.module.id)
        assert after_removal[key][0] == unplaced[key][0] + 60
    undone = await async_client.post(
        f"{URL}/{removed.json()['edit_id']}/undo", headers=school.headers
    )
    assert undone.status_code == 200, undone.text
    assert (await school.timetable())["1"][:4] == (after(2), 10, large.id, both)
    assert await school.unplaced() == unplaced


async def test_f5_r31_the_debt_loses_its_lesson_and_undo_gives_it_back(db_session, async_client):
    school = await seed_school(db_session, "debt")
    lesson = await school.lesson(1, MONDAY, 9)
    await school.recover(lesson, await school.debt("scheduler_lesson_log_v1:9000"))
    await school.publish()

    places = await async_client.get(
        f"{URL}/places",
        params={"lesson_id": lesson.id, "week_start": MONDAY.isoformat()},
        headers=school.headers,
    )
    assert places.json()["lesson"]["recovers_debt"] is True
    removed = await async_client.post(f"{URL}/remove", json=shown(lesson), headers=school.headers)
    assert removed.status_code == 200, removed.text
    assert await school.recovered() == {}
    undone = await async_client.post(
        f"{URL}/{removed.json()['edit_id']}/undo", headers=school.headers
    )

    assert undone.status_code == 200, undone.text
    assert await school.recovered() == {"1": 60}


async def test_f5_r30_removing_the_source_of_a_pending_proposal(
    db_session, async_client, monkeypatch
):
    school = await seed_school(db_session, "source", modules=(180,))
    first = await school.lesson(1, MONDAY, 9)
    await school.lesson(2, after(1), 9)
    await school.publish()
    await run_job(db_session, monkeypatch, school.seed, key="pending", now=NOW)
    proposal = await current_proposal(db_session, school.seed.organization.id)
    copies = select(SchedulerLessonV1.id).where(SchedulerLessonV1.source_lesson_id == first.id)
    assert await db_session.scalar(copies) is not None
    await db_session.commit()

    removed = await async_client.post(f"{URL}/remove", json=shown(first), headers=school.headers)

    assert removed.status_code == 200, removed.text
    assert await db_session.scalar(copies) is None
    with pytest.raises(ProposalConflict) as conflict:
        await approve_proposal(
            db_session,
            organization_id=school.seed.organization.id,
            proposal_id=proposal["proposal_id"],
            decided_by_membership_id=school.seed.membership.id,
            now_utc=NOW,
        )
    assert conflict.value.code == "proposal_stale"


async def test_f5_r21_with_logs_off_each_hour_counts_once(db_session, async_client):
    school = await seed_school(db_session, "settle", modules=(180,))
    unit, room = school.seed.assignment, school.seed.room.id
    first = await school.lesson(1, MONDAY, 9)
    second = await school.lesson(2, after(1), 9)
    db_session.add(
        models.OrganizationSettings(
            organization_id=school.seed.organization.id,
            lesson_logs_enabled=False,
            lesson_approval_enabled=False,
        )
    )
    await school.publish()
    for path, body in (
        ("move", shown(first, **slot(after(2), 10, room))),
        ("remove", shown(second)),
        ("create", creation(unit, after(3), 11, room)),
    ):
        response = await async_client.post(f"{URL}/{path}", json=body, headers=school.headers)
        assert response.status_code in (200, 201), response.text
    await db_session.commit()

    later = datetime.combine(after(7), datetime.min.time(), tzinfo=UTC)
    await settle_past_lessons(
        db_session, school.seed.organization.id, school.seed.year, later + timedelta(hours=7)
    )
    await db_session.commit()

    credited = await db_session.scalar(select(func.sum(CurricularExecutionCredit.delta_minutes)))
    logged = await db_session.scalar(select(func.count()).select_from(SchedulerLessonLogV1))
    assert (credited, logged) == (120, 2)
    assert await db_session.scalar(select(func.count()).select_from(CurricularDebtRevision)) == 0


async def test_an_absence_already_in_debt_is_not_an_hour_to_place(db_session, async_client):
    """The minutes of an absence are debt. Removing another lesson does not add them."""
    school = await seed_school(db_session, "twice", modules=(120,))
    missed = await school.lesson(1, MONDAY, 9)
    other = await school.lesson(2, after(1), 9)
    await school.miss(missed)
    await school.publish()

    response = await async_client.post(f"{URL}/remove", json=shown(other), headers=school.headers)

    assert response.status_code == 200, response.text
    assert await school.unplaced() == {
        (school.seed.assignment.id, school.seed.module.id): (60, "REMOVED_BY_HAND")
    }


@pytest.mark.parametrize("modules", [(120,), (60, 60, 60)])
async def test_a_new_lesson_recovers_the_debt_before_the_hours_to_place(
    db_session, async_client, modules
):
    """The absence is in debt and not in the hours to place: undoing gives none of them."""
    school = await seed_school(db_session, f"back{len(modules)}", modules=modules)
    missed = await school.lesson(1, after(-14), 9)
    await school.lesson(2, after(1), 9)
    await school.miss(missed)
    await school.debt(f"scheduler_lesson_log_v1:{missed.id}")
    await school.publish()
    unplaced = await school.unplaced()

    created = await async_client.post(
        f"{URL}/create",
        json=creation(school.seed.assignment, after(2), 9, school.seed.room.id),
        headers=school.headers,
    )

    assert created.status_code == 201, created.text
    assert await school.recovered() == {"3": 60}
    assert await school.unplaced() == unplaced
    undone = await async_client.post(
        f"{URL}/{created.json()['edit_id']}/undo", headers=school.headers
    )
    assert undone.status_code == 200, undone.text
    assert await school.recovered() == {}
    assert await school.unplaced() == unplaced

    again = await async_client.post(
        f"{URL}/{undone.json()['edit_id']}/undo", headers=school.headers
    )
    assert again.status_code == 200, again.text
    assert await school.recovered() == {"3": 60}
    assert await school.unplaced() == unplaced


async def test_an_undone_lesson_recovers_the_debt_that_nothing_else_can(
    db_session, async_client, monkeypatch
):
    """The absence came after the removal, and no hour to place is left for its debt."""
    school = await seed_school(db_session, "late", modules=(120,))
    await school.lesson(1, after(-6), 9)
    second = await school.lesson(2, after(-5), 9)
    await school.publish()
    removed = await async_client.post(f"{URL}/remove", json=shown(second), headers=school.headers)
    await async_client.post(
        f"{URL}/create",
        json=creation(school.seed.assignment, after(-5), 11, school.seed.room.id),
        headers=school.headers,
    )
    third = await db_session.get(SchedulerLessonV1, await school.id_of(3))
    await school.miss(third)
    log = await db_session.scalar(
        select(SchedulerLessonLogV1).where(SchedulerLessonLogV1.lesson_id == third.id)
    )
    log.decision, log.decided_at = "GAP", NOW
    log.decided_by_membership_id = school.seed.membership.id
    await school.debt(f"scheduler_lesson_log_v1:{third.id}")
    await db_session.commit()

    undone = await async_client.post(
        f"{URL}/{removed.json()['edit_id']}/undo", headers=school.headers
    )

    assert undone.status_code == 200, undone.text
    assert await school.recovered() == {"2": 60}
    await db_session.commit()
    await run_generation(db_session, monkeypatch, school.seed, key="late", now=NOW)


async def test_undoing_two_removals_brings_back_both_lessons_as_they_were(db_session, async_client):
    school = await seed_school(db_session, "both", modules=(90,))
    lessons = [await school.lesson(1, MONDAY, 9), await school.lesson(2, after(1), 9, credit=30)]
    await school.publish()
    before = await school.timetable()
    removed = [
        await async_client.post(f"{URL}/remove", json=shown(row), headers=school.headers)
        for row in reversed(lessons)
    ]

    undone = [
        await async_client.post(f"{URL}/{row.json()['edit_id']}/undo", headers=school.headers)
        for row in removed
    ]

    assert [row.status_code for row in undone] == [200, 200], undone[1].text
    assert await school.timetable() == before
    assert await school.unplaced() == {}


async def test_an_undone_lesson_never_recovers_more_than_it_gives(db_session, async_client):
    school = await seed_school(db_session, "over", modules=(150,))
    await school.lesson(1, after(-6), 9)
    last = await school.lesson(2, after(-3), 9)
    await school.recover(last, await school.debt("scheduler_lesson_log_v1:9000", 120))
    await school.publish()
    removed = await async_client.post(f"{URL}/remove", json=shown(last), headers=school.headers)
    await async_client.post(
        f"{URL}/create",
        json=creation(school.seed.assignment, after(-5), 9, school.seed.room.id),
        headers=school.headers,
    )

    undone = await async_client.post(
        f"{URL}/{removed.json()['edit_id']}/undo", headers=school.headers
    )

    assert undone.json()["lesson"]["credit_minutes"] == 30
    assert await school.recovered() == {"2": 30, "3": 60}


async def test_a_lesson_in_the_place_of_one_that_recovered_debt_keeps_the_generation_possible(
    db_session, async_client, monkeypatch
):
    school = await seed_school(db_session, "instead", modules=(120,))
    await school.lesson(1, after(-6), 9)
    last = await school.lesson(2, after(-3), 9)
    await school.recover(last, await school.debt("scheduler_lesson_log_v1:9000"))
    await school.publish()
    await async_client.post(f"{URL}/remove", json=shown(last), headers=school.headers)
    created = await async_client.post(
        f"{URL}/create",
        json=creation(school.seed.assignment, after(-5), 9, school.seed.room.id),
        headers=school.headers,
    )
    assert created.status_code == 201, created.text
    assert await school.unplaced() == {}

    await run_generation(db_session, monkeypatch, school.seed, key="instead", now=NOW)


@pytest.mark.parametrize("first_day", [-5, 28])
async def test_the_next_generation_completes_a_unit_left_with_a_partial_lesson(
    db_session, async_client, monkeypatch, first_day
):
    """Inside and outside the stability window."""
    school = await seed_school(db_session, f"rest{first_day + 5}", modules=(90,))
    first = await school.lesson(1, after(first_day), 9)
    await school.lesson(2, after(first_day + 1), 9, credit=30)
    await school.publish()

    removed = await async_client.post(f"{URL}/remove", json=shown(first), headers=school.headers)

    assert removed.status_code == 200, removed.text
    await db_session.commit()
    await run_generation(db_session, monkeypatch, school.seed, key="complete", now=NOW)
    school.version = await db_session.get(
        SchedulerVersionV1, int(school.seed.state.active_schedule_version_id)
    )
    pieces = [row for lesson in (await school.timetable()).values() for row in lesson[4]]
    assert sum(minutes for _module, _offset, minutes in pieces) == 90
    assert await school.unplaced() == {}


async def _add_class(school, name: str) -> models.Class:
    class_ = models.Class(
        name=name,
        size=18,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=school.seed.course.id,
        organization_id=school.seed.organization.id,
    )
    school.db.add(class_)
    await school.db.flush()
    return class_


async def test_f6_r21_week_offers_match_each_hour_for_five_classes(
    db_session, async_client, monkeypatch
):
    """W02: one answer per class equals the single-hour answer, without closed hours."""
    from app.api.v1.endpoints import lesson_edits

    midweek = datetime(2026, 11, 11, 9, 30, tzinfo=UTC)
    monkeypatch.setattr(lesson_edits, "_now", lambda: midweek)
    school = await seed_school(db_session, "weekfive", modules=(600,))
    org = school.seed.organization.id
    class_b, assignment_b, link_b = await second_class(school, minutes=600)
    class_c = await _add_class(school, "C")
    class_d = await _add_class(school, "D")
    class_e = await _add_class(school, "E")
    group = models.JointLessonGroup(organization_id=org, subject_id=school.seed.subject.id)
    db_session.add(group)
    await db_session.flush()
    link_a = await link_id(db_session, school.seed, school.seed.class_.id)
    for link in (link_a, link_b.id):
        await db_session.execute(
            models.joint_lesson_group_member.insert().values(
                organization_id=org, group_id=group.id, class_subject_link_id=link
            )
        )
    await db_session.execute(
        models.joint_lesson_group_module.insert().values(
            organization_id=org, group_id=group.id, module_id=school.seed.module.id
        )
    )
    large = await school.room("Grande")
    large.capacity = 60
    joint = [
        await school.lesson(1, after(2), 10, assignment=owner, room=large)
        for owner in (school.seed.assignment, assignment_b)
    ]
    for row in joint:
        row.teaching_unit_key = f"J:{group.id}"
    complete_b = await school.subject("B Completa", modules=(60,), class_id=class_b.id)
    busy_c = await school.subject("Ocupada", modules=(240,), class_id=class_c.id)
    await school.subject("Livre", modules=(240,), class_id=class_c.id)
    busy_d = await school.subject(
        "Ocupa", modules=(240,), class_id=class_d.id, teacher_id=busy_c.teacher_id
    )
    complete_d = await school.subject("D Completa", modules=(60,), class_id=class_d.id)
    await school.subject("E", modules=(300,), class_id=class_e.id)
    await school.lesson(2, after(4), 10, assignment=complete_b)
    await school.lesson(3, after(4), 9, assignment=busy_d)
    await school.lesson(4, after(2), 11, assignment=complete_d)
    holiday = models.SchoolCalendarEvent(
        organization_id=org,
        name="Feriado",
        start_date=after(3),
        end_date=after(3),
        event_type=models.CalendarEventType.national_holiday,
        source=models.CalendarEventSource.manual,
    )
    fct = models.SchoolCalendarEvent(
        organization_id=org,
        name="FCT",
        start_date=after(4),
        end_date=after(4),
        event_type=models.CalendarEventType.internship_flow,
        source=models.CalendarEventSource.manual,
    )
    db_session.add_all((holiday, fct))
    await db_session.flush()
    db_session.add(
        models.SchoolCalendarEventClass(
            organization_id=org,
            calendar_event_id=fct.id,
            class_id=school.seed.class_.id,
        )
    )
    await db_session.flush()
    await school.publish()
    classes = {
        "A": school.seed.class_.id,
        "B": class_b.id,
        "C": class_c.id,
        "D": class_d.id,
        "E": class_e.id,
    }
    expected = {
        "A": {(after(2), "11:00:00"), (after(2), "12:00:00")},
        "B": {
            (after(2), "11:00:00"),
            (after(2), "12:00:00"),
            (after(4), "09:00:00"),
            (after(4), "11:00:00"),
            (after(4), "12:00:00"),
        },
        "C": {(after(2), f"{hour:02}:00:00") for hour in (10, 11, 12)}
        | {(after(4), f"{hour:02}:00:00") for hour in (9, 10, 11, 12)},
        "D": {
            (after(2), "10:00:00"),
            (after(2), "12:00:00"),
            (after(4), "10:00:00"),
            (after(4), "11:00:00"),
            (after(4), "12:00:00"),
        },
    }
    expected["E"] = expected["C"]
    answers = {}
    for name, class_id in classes.items():
        response = await async_client.get(
            f"{URL}/week-offers",
            params={"class_id": class_id, "week_start": MONDAY.isoformat()},
            headers=school.headers,
        )
        assert response.status_code == 200, response.text
        answers[name] = response.json()
    for name, class_id in classes.items():
        slots = answers[name]
        keys = [(date.fromisoformat(row["date"]), row["start_time"]) for row in slots]
        assert keys == sorted(keys)
        assert set(keys) == expected[name]
        assert all(set(row) == {"date", "start_time", "end_time", "offers"} for row in slots)
        for row in slots:
            single = await async_client.get(
                f"{URL}/offers",
                params={
                    "class_id": class_id,
                    "date": row["date"],
                    "start_time": row["start_time"],
                    "end_time": row["end_time"],
                },
                headers=school.headers,
            )
            assert single.status_code == 200, single.text
            assert row["offers"] == single.json()
            names = [offer["subject_name"] for offer in row["offers"]]
            if name == "B":
                assert "B Completa" not in names
            if name == "D":
                assert "D Completa" not in names
    busy_slot = next(
        row
        for row in answers["C"]
        if date.fromisoformat(row["date"]) == after(4) and row["start_time"] == "09:00:00"
    )
    busy_reasons = {offer["subject_name"]: offer["reasons"] for offer in busy_slot["offers"]}
    assert busy_reasons["Livre"] == []
    assert "TEACHER_BUSY" in busy_reasons["Ocupada"]


async def test_f6_r22_week_offers_keep_the_same_query_count_and_are_fast(
    db_session, runtime_db_session, async_client
):
    """W02: 9 or 34 empty hours cost the same queries, and 34 empty hours stay fast."""
    school = await seed_school(db_session, "weekbudget", modules=(2400,))
    org = school.seed.organization.id
    extra_hours = (8, 13, 14)
    db_session.add_all(
        models.Timeslot(
            organization_id=org,
            day_of_week=day,
            start_time=time(hour),
            end_time=time(hour + 1),
        )
        for day in range(5)
        for hour in extra_hours
    )
    await school.subject("Segunda", modules=(1200,))
    await school.subject("Terceira", modules=(1200,))
    await db_session.flush()
    hours = (8, 9, 10, 11, 12, 13, 14)
    nine_week, wide_week = MONDAY, MONDAY + timedelta(days=7)
    key = 1
    left = 26
    for day in range(5):
        for hour in hours:
            if left:
                await school.lesson(key, nine_week + timedelta(days=day), hour)
                key += 1
                left -= 1
    await school.lesson(key, wide_week, 8)
    await school.publish()
    engine = runtime_db_session.get_bind()
    statements: list[str] = []

    def record(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        narrow = await async_client.get(
            f"{URL}/week-offers",
            params={"class_id": school.seed.class_.id, "week_start": nine_week.isoformat()},
            headers=school.headers,
        )
        narrow_queries = len(statements)
        statements.clear()
        started = perf_counter()
        wide = await async_client.get(
            f"{URL}/week-offers",
            params={"class_id": school.seed.class_.id, "week_start": wide_week.isoformat()},
            headers=school.headers,
        )
        elapsed = perf_counter() - started
        wide_queries = len(statements)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert narrow.status_code == 200, narrow.text
    assert wide.status_code == 200, wide.text
    assert len(narrow.json()) == 9
    assert len(wide.json()) == 34
    assert wide_queries == narrow_queries
    assert elapsed < 2.0
