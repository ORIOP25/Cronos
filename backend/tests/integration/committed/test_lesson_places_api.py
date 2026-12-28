"""The places of one published lesson, read from a part of the year (F5-R22, F5-R26)."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import pytest
from manual_edit_support import (
    HOURS,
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

from app import models
from app.scheduler.domain.candidate import SchedulingStrategy
from app.scheduler.domain.manual_edit import HandEditor
from app.scheduler.infrastructure.snapshot import SnapshotScope, load_snapshot
from tests._support.db_fixtures import create_teacher_user

pytestmark = pytest.mark.postgresql


async def test_each_time_of_the_week_is_possible_or_says_why(db_session, async_client):
    school = await seed_school(db_session, "places")
    other = await school.subject("Outra")
    lesson = await school.lesson(1, MONDAY, 9)
    await school.lesson(2, MONDAY, 10, assignment=other)
    await school.publish()

    response = await async_client.get(
        f"{URL}/places",
        params={"lesson_id": lesson.id, "week_start": MONDAY.isoformat()},
        headers=school.headers,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["lock"] is None
    assert body["lesson"]["subject_name"] == "Subject"
    assert body["lesson"]["class_names"] == ["A"]
    places = {(row["date"], row["start_time"][:2]): row for row in body["places"]}
    # The whole grid but the hour that the lesson has.
    assert len(places) == len(body["places"]) == 5 * len(HOURS) - 1
    assert places[(MONDAY.isoformat(), "10")]["reasons"][0] == "CLASS_BUSY"
    free = places[(after(1).isoformat(), "09")]
    assert (free["reasons"], free["room_name"]) == ([], "Sala")


async def test_the_week_can_be_another_one_and_today_has_no_past_hours(db_session, async_client):
    school = await seed_school(db_session, "week")
    lesson = await school.lesson(1, MONDAY, 9)
    await school.publish()

    response = await async_client.get(
        f"{URL}/places",
        params={"lesson_id": lesson.id, "week_start": after(-14).isoformat()},
        headers=school.headers,
    )

    assert {tuple(row["reasons"]) for row in response.json()["places"]} == {("PAST",)}


async def test_only_the_direction_of_the_same_school_sees_the_places(db_session, async_client):
    school = await seed_school(db_session, "mine")
    lesson = await school.lesson(1, MONDAY, 9)
    await create_teacher_user(
        db_session,
        clerk_user_id="mine_teacher",
        org_id=school.seed.organization.id,
        teacher_id=school.seed.assignment.teacher_id,
    )
    await school.publish()
    neighbour = await seed_school(db_session, "theirs")
    await neighbour.lesson(1, MONDAY, 9)
    await neighbour.publish()
    params = {"lesson_id": lesson.id, "week_start": MONDAY.isoformat()}

    teacher = await async_client.get(
        f"{URL}/places", params=params, headers={"Authorization": "Bearer test_mine_teacher"}
    )
    outsider = await async_client.get(f"{URL}/places", params=params, headers=neighbour.headers)

    assert teacher.status_code == 403
    assert outsider.status_code == 409
    assert outsider.json()["detail"]["code"] == "lesson_changed"


async def test_f5_r26_a_part_of_the_year_gives_the_answers_of_the_whole_year(db_session):
    """200 random places, read with and without the scope."""
    rng = random.Random(5)
    school = await seed_school(db_session, "scope", modules=(600, 600))
    class_b, first_b, _link = await second_class(school, minutes=600)
    teacher_a = school.seed.assignment.teacher_id
    units = [
        school.seed.assignment,
        first_b,
        await school.subject("Duas", modules=(300, 300)),
        await school.subject("Três", modules=(900,), class_id=class_b.id),
        await school.subject(
            "Quatro", modules=(400, 200), class_id=class_b.id, teacher_id=teacher_a
        ),
    ]
    rooms = [school.seed.room, await school.room("Dois"), await school.room("Três")]
    taken: set[tuple] = set()
    lessons = []
    for week in range(-3, 4):
        for _ in range(16):
            unit, room = rng.choice(units), rng.choice(rooms)
            day, hour = after(7 * week + rng.randrange(5)), rng.choice(HOURS)
            claims = {
                (day, hour, "class", unit.class_id),
                (day, hour, "teacher", unit.teacher_id),
                (day, hour, "room", room.id),
            }
            given = sum(row.credit_minutes for row, owner in lessons if owner is unit)
            if claims & taken or given + 60 > sum(m for _, m in school.modules[unit.id]):
                continue
            taken |= claims
            key = len(lessons) + 1
            lessons.append((await school.lesson(key, day, hour, assignment=unit, room=room), unit))
    # Absences leave the later lessons of the unit with modules that are not in order.
    absences = [row for row, _unit in lessons if row.starts_at < NOW][::5]
    for row in absences:
        await school.miss(row)
    assert len(absences) > 2
    await school.publish()

    async def editor(scope=None):
        bundle = await load_snapshot(
            db_session,
            school.seed.organization.id,
            strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
            now_utc=NOW,
            scope=scope,
        )
        return HandEditor(bundle.snapshot, bundle.outside_plan), bundle.periods

    whole, periods = await editor()
    on_grid = {row for row in periods if whole.snapshot.on_grid(row)}
    # The full load releases nothing here, so both see the same timetable.
    assert len(whole.lessons) == len(lessons) - len(absences)
    compared, accepted = 0, 0
    future = [row for row in lessons if row[0].starts_at > NOW]
    while compared < 200:
        lesson, unit = rng.choice(future)
        monday = after(7 * rng.randrange(-1, 4))
        dates = frozenset(
            start + timedelta(days=offset)
            for start in (monday, lesson.school_date - timedelta(days=lesson.school_date.weekday()))
            for offset in range(7)
        )
        part, _periods = await editor(SnapshotScope(dates, frozenset({unit.id})))
        week = sorted(
            (row for row in on_grid if monday <= row.school_date < monday + timedelta(days=7)),
            key=lambda row: row.start_utc,
        )
        answers = []
        for judge in (part, whole):
            mine = next(row for row in judge.lessons if row.lesson_id == int(lesson.stable_key))
            answers.append(
                [
                    (row.period, row.verdict, row.lesson and row.lesson.room_id)
                    for row in judge.places(mine, week)
                ]
                + [judge.judge(mine, None)]
            )
        differences = [(a, b) for a, b in zip(*answers, strict=True) if a != b]
        assert differences == []
        compared += len(answers[0])
        accepted += sum(row[1].accepted for row in answers[0][:-1])
    assert 0 < accepted < compared


@pytest.mark.parametrize("logs", [True, False])
async def test_an_absence_does_not_stop_the_edits_of_the_week(
    db_session, async_client, monkeypatch, logs
):
    """A class missed Monday. Its Tuesday lesson has no record yet, and it is Wednesday."""
    from app.api.v1.endpoints import lesson_edits

    wednesday = datetime(2026, 11, 11, 7, 0, tzinfo=UTC)
    monkeypatch.setattr(lesson_edits, "_now", lambda: wednesday)
    school = await seed_school(db_session, f"absence{logs}", modules=(60, 120))
    (_m1, _), (m2, _) = school.modules[school.seed.assignment.id]
    other = await school.subject("Outra")
    missed = await school.lesson(1, MONDAY, 9)
    await school.lesson(2, after(1), 9)
    third = await school.lesson(3, after(3), 9)
    free = await school.lesson(4, after(3), 10, assignment=other)
    db_session.add(
        models.OrganizationSettings(
            organization_id=school.seed.organization.id,
            lesson_logs_enabled=logs,
            lesson_approval_enabled=logs,
        )
    )
    await school.miss(missed)
    await school.publish()
    room = school.seed.room.id
    before = await school.timetable()

    places = await async_client.get(
        f"{URL}/places",
        params={"lesson_id": free.id, "week_start": MONDAY.isoformat()},
        headers=school.headers,
    )
    offers = await async_client.get(
        f"{URL}/offers",
        params={
            "class_id": school.seed.class_.id,
            "date": after(4).isoformat(),
            "start_time": "11:00",
            "end_time": "12:00",
        },
        headers=school.headers,
    )
    moved = [
        await async_client.post(
            f"{URL}/move", json=shown(row, **slot(after(4), hour, room)), headers=school.headers
        )
        for row, hour in ((free, 10), (third, 9))
    ]

    assert [row.status_code for row in (places, offers, *moved)] == [200] * 4, places.text
    timetable = await school.timetable()
    # The lesson that already passed keeps its modules. The one ahead takes the next ones.
    assert timetable["2"] == before["2"]
    assert timetable["3"][4] == [(m2, 0, 60)]
