"""Public free rooms page and its settings return only free hours of each room."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select, text

from app import models
from app.config import settings
from app.scheduler.infrastructure.models import (
    SchedulerGroupLessonV1,
    SchedulerLessonLogV1,
)
from tests._support.scheduler_v1 import V1Seed, add_lesson, add_version, seed_v1_assignment
from tests.integration.committed.manual_edit_support import School, seed_school

pytestmark = pytest.mark.postgresql

API = settings.API_V1_STR
TODAY = date(2026, 11, 9)
LAST_DAY = date(2026, 11, 23)
MOMENT = datetime(2026, 11, 2, 8, 0, tzinfo=UTC)
TOKEN = "freeRoomsTokenA012345"
OTHER_TOKEN = "freeRoomsTokenB012345"
PUBLIC_TOKEN = "publicTokenA0123456789"
SETTINGS_ENDPOINT = "/api/v1/school/settings/free-rooms"
SETTINGS_REGENERATE = f"{SETTINGS_ENDPOINT}/regenerate"
UNAVAILABLE = {
    "code": "free_rooms_unavailable",
    "message": "Este link não está disponível.",
}
DAY_OUTSIDE = {
    "code": "free_rooms_day_outside",
    "message": "Escolha um dia de hoje a 14 dias.",
}


@pytest.fixture(autouse=True)
def frozen_today(monkeypatch):
    from app.services import grid_version_service

    async def _today(db, organization_id):
        return TODAY

    monkeypatch.setattr(grid_version_service, "school_today", _today)


def _free_rooms_url(token: str = TOKEN) -> str:
    return f"{API}/public/free-rooms/{token}"


async def _get(async_client, *, day: date | None = None, token: str = TOKEN):
    params = {"day": day.isoformat()} if day is not None else None
    return await async_client.get(_free_rooms_url(token), params=params)


async def _settings(
    school: School,
    *,
    enabled: bool = True,
    token: str | None = TOKEN,
    public_token: str | None = None,
) -> models.OrganizationSettings:
    row = models.OrganizationSettings(
        organization_id=school.seed.organization.id,
        free_rooms_enabled=enabled,
        free_rooms_token=token,
        public_timetable_enabled=public_token is not None,
        public_timetable_token=public_token,
    )
    school.db.add(row)
    await school.db.flush()
    return row


async def _room(
    school: School,
    name: str,
    *,
    building_id: int | None = None,
    archived: bool = False,
    capacity: int = 30,
    computers: int = 0,
) -> models.Room:
    room = models.Room(
        name=name,
        capacity=capacity,
        computers=computers,
        is_archived=archived,
        organization_id=school.seed.organization.id,
        room_type_id=school.seed.room.room_type_id,
        **({"building_id": building_id} if building_id is not None else {}),
    )
    school.db.add(room)
    await school.db.flush()
    return room


async def _building_with_grid(
    school: School,
    name: str,
    code: str,
    sort_order: int,
    times: tuple[tuple[int, int], ...],
) -> models.SchoolBuilding:
    org = school.seed.organization.id
    building = models.SchoolBuilding(
        organization_id=org,
        name=name,
        code=code,
        has_own_grid=True,
        sort_order=sort_order,
    )
    school.db.add(building)
    await school.db.flush()
    version = models.GridVersion(
        organization_id=org,
        building_id=building.id,
        effective_date=date(2026, 8, 1),
        state=models.GridVersionState.ACTIVE,
    )
    school.db.add(version)
    await school.db.flush()
    school.db.add_all(
        models.Timeslot(
            organization_id=org,
            grid_version_id=version.id,
            day_of_week=TODAY.weekday(),
            start_time=time(start),
            end_time=time(end),
        )
        for start, end in times
    )
    await school.db.flush()
    return building


def _log(
    seed: V1Seed,
    lesson_id: int,
    *,
    decision: str | None = None,
    status: str = "OCCURRENCE",
    withdrawn_at: datetime | None = None,
) -> SchedulerLessonLogV1:
    revoked = status == "REVOKED"
    return SchedulerLessonLogV1(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        lesson_id=lesson_id,
        status=status,
        decision=decision,
        decided_at=MOMENT if decision else None,
        decided_by_membership_id=seed.membership.id if decision else None,
        withdrawn_at=withdrawn_at,
        revoked_at=MOMENT if revoked else None,
        revoked_by_membership_id=seed.membership.id if revoked else None,
        revoked_reason="Reversão" if revoked else None,
        logged_by_membership_id=seed.membership.id,
        logged_at=MOMENT,
        created_at=MOMENT,
        updated_at=MOMENT,
    )


async def _rule(
    school: School,
    kind: str,
    rooms: list[models.Room],
    *,
    audience: dict | None = None,
    start_time: time | None = None,
    end_time: time | None = None,
) -> models.SchoolRule:
    org = school.seed.organization.id
    targets = [models.SchoolRuleTarget(organization_id=org, room_id=room.id) for room in rooms]
    if audience:
        targets.append(models.SchoolRuleTarget(organization_id=org, **audience))
    rule = models.SchoolRule(
        organization_id=org,
        kind=kind,
        strength="HARD",
        target_count=len(targets),
        targets=targets,
        start_time=start_time,
        end_time=end_time,
    )
    school.db.add(rule)
    await school.db.flush()
    return rule


def _free_by_room(body: dict) -> dict[str, list[tuple[str, str]]]:
    return {
        room["name"]: [(slot["start_time"], slot["end_time"]) for slot in room["free"]]
        for building in body["buildings"]
        for room in building["rooms"]
    }


def _keys(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from _keys(item)


async def test_off_by_default_and_unknown_or_disabled_links_are_unavailable(
    async_client, db_session
):
    seed = await seed_v1_assignment(db_session)
    await db_session.commit()

    unknown = await _get(async_client)

    row = models.OrganizationSettings(
        organization_id=seed.organization.id,
        free_rooms_enabled=False,
        free_rooms_token=TOKEN,
    )
    db_session.add(row)
    await db_session.commit()
    disabled = await _get(async_client)

    for response in (unknown, disabled):
        assert response.status_code == 404
        detail = response.json()["detail"]
        assert {"code": detail["code"], "message": detail["message"]} == UNAVAILABLE


async def test_a_token_with_a_nul_byte_answers_like_an_unknown_token(async_client, db_session):
    await seed_v1_assignment(db_session)
    await db_session.commit()

    unknown = await _get(async_client, token="unknownTokenZZZZZZZZZ")
    nul = await _get(async_client, token="%00abc")

    assert nul.status_code == unknown.status_code == 404
    for response in (nul, unknown):
        detail = response.json()["detail"]
        assert {"code": detail["code"], "message": detail["message"]} == UNAVAILABLE


async def test_an_enabled_link_shows_the_free_hours_of_each_room(async_client, db_session):
    school = await seed_school(db_session, "hours")
    await _settings(school)
    await db_session.commit()

    response = await _get(async_client)

    assert response.status_code == 200
    assert response.json() == {
        "school_name": school.seed.organization.name,
        "today": "2026-11-09",
        "last_day": "2026-11-23",
        "day": "2026-11-09",
        "state": "OPEN",
        "buildings": [
            {
                "name": "Edifício 1",
                "rooms": [
                    {
                        "name": "Sala",
                        "capacity": 25,
                        "computers": 0,
                        "free": [{"start_time": "09:00", "end_time": "13:00"}],
                    }
                ],
            }
        ],
    }


async def test_gap_frees_the_room_and_an_undecided_absence_keeps_it_busy(async_client, db_session):
    school = await seed_school(db_session, "gap")
    await _settings(school)
    gap_room = await school.room("Sala GAP")
    pending_room = await school.room("Sala Pendente")
    gap_lesson = await school.lesson(1, TODAY, 9, room=gap_room)
    pending_lesson = await school.lesson(2, TODAY, 10, room=pending_room)
    db_session.add_all(
        (
            _log(school.seed, gap_lesson.id, decision="GAP"),
            _log(school.seed, pending_lesson.id, decision=None),
        )
    )
    await db_session.commit()

    response = await _get(async_client)

    assert response.status_code == 200
    free = _free_by_room(response.json())
    assert free["Sala GAP"] == [("09:00", "13:00")]
    assert free["Sala Pendente"] == [("09:00", "10:00"), ("11:00", "13:00")]


@pytest.mark.parametrize("status", ["COMPLETED", "SUBMITTED", "REJECTED"])
async def test_an_old_gap_log_that_is_not_an_occurrence_keeps_the_room_busy(
    async_client, db_session, status
):
    school = await seed_school(db_session, "stale")
    await _settings(school)
    lesson = await school.lesson(1, TODAY, 9)
    db_session.add(_log(school.seed, lesson.id, decision="GAP", status=status))
    await db_session.commit()

    response = await _get(async_client)

    assert response.status_code == 200
    assert _free_by_room(response.json())["Sala"] == [("10:00", "13:00")]


async def test_a_withdrawn_log_frees_the_room_and_a_revoked_log_keeps_it_busy(
    async_client, db_session
):
    school = await seed_school(db_session, "logs")
    await _settings(school)
    withdrawn_room = await school.room("Sala Retirada")
    revoked_room = await school.room("Sala Revertida")
    withdrawn_lesson = await school.lesson(1, TODAY, 9, room=withdrawn_room)
    revoked_lesson = await school.lesson(2, TODAY, 10, room=revoked_room)
    db_session.add_all(
        (
            _log(
                school.seed,
                withdrawn_lesson.id,
                decision="GIVEN",
                withdrawn_at=MOMENT,
            ),
            _log(
                school.seed,
                revoked_lesson.id,
                decision="GAP",
                status="REVOKED",
            ),
        )
    )
    await db_session.commit()

    response = await _get(async_client)

    assert response.status_code == 200
    free = _free_by_room(response.json())
    assert free["Sala Retirada"] == [("09:00", "13:00")]
    assert free["Sala Revertida"] == [("09:00", "10:00"), ("11:00", "13:00")]


async def test_a_substitution_puts_the_block_room_and_hours_busy(async_client, db_session):
    school = await seed_school(db_session, "sub")
    await _settings(school)
    original_room = await school.room("Sala Original")
    substitute_room = await school.room("Sala Substituta")
    lesson = await school.lesson(1, TODAY, 9, room=original_room)
    log = _log(school.seed, lesson.id, decision="SUBSTITUTED")
    db_session.add(log)
    await db_session.flush()
    slot = await db_session.scalar(
        select(models.Timeslot).where(
            models.Timeslot.organization_id == school.seed.organization.id,
            models.Timeslot.day_of_week == TODAY.weekday(),
            models.Timeslot.start_time == time(9, 0),
        )
    )
    db_session.add(
        models.OperationalScheduleBlock(
            organization_id=school.seed.organization.id,
            origin_kind=models.OperationalBlockOrigin.V1,
            source_v1_lesson_log_id=log.id,
            substitute_curricular_assignment_id=school.seed.assignment.id,
            date=TODAY,
            timeslot_id=slot.id,
            room_id=substitute_room.id,
            class_id=school.seed.class_.id,
            teacher_id=school.seed.assignment.teacher_id,
            subject_id=school.seed.subject.id,
            status=models.OperationalBlockStatus.ACTIVE,
            execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
        )
    )
    await db_session.commit()

    response = await _get(async_client)

    assert response.status_code == 200
    free = _free_by_room(response.json())
    assert free["Sala Original"] == [("09:00", "13:00")]
    assert free["Sala Substituta"] == [("10:00", "13:00")]


async def test_a_published_group_lesson_keeps_its_room_busy(async_client, db_session):
    school = await seed_school(db_session, "group")
    await _settings(school)
    group_room = await school.room("Sala Grupo")
    group = models.StudentGroup(
        organization_id=school.seed.organization.id,
        name="Grupo Inventado",
        teacher_id=school.seed.assignment.teacher_id,
        room_id=group_room.id,
        subject_id=None,
        weekly_minutes=60,
        lessons_per_day=1,
        class_count=0,
    )
    db_session.add(group)
    await db_session.flush()
    db_session.add(
        SchedulerGroupLessonV1(
            organization_id=school.seed.organization.id,
            school_year_id=school.seed.year.id,
            version_id=school.version.id,
            group_id=group.id,
            stable_key="g-free-rooms",
            teacher_id=school.seed.assignment.teacher_id,
            room_id=group_room.id,
            starts_at=datetime.combine(TODAY, time(10), tzinfo=UTC),
            ends_at=datetime.combine(TODAY, time(11), tzinfo=UTC),
        )
    )
    await db_session.commit()

    response = await _get(async_client)

    assert response.status_code == 200
    free = _free_by_room(response.json())
    assert free["Sala Grupo"] == [("09:00", "10:00"), ("11:00", "13:00")]


async def test_rules_close_reserved_and_forbidden_rooms_but_not_forbidden_with_an_audience(
    async_client, db_session
):
    school = await seed_school(db_session, "rules")
    await _settings(school)
    reserved = await school.room("Sala Reservada")
    forbidden = await school.room("Sala Interdita")
    teacher_room = await school.room("Sala Proibida ao Professor")
    class_room = await school.room("Sala Proibida à Turma")
    subject_room = await school.room("Sala Proibida à Disciplina")
    course_room = await school.room("Sala Proibida ao Curso")
    await _rule(
        school,
        "ROOM_RESERVED",
        [reserved],
        audience={"teacher_id": school.seed.assignment.teacher_id},
        start_time=time(10),
        end_time=time(11),
    )
    await _rule(school, "ROOM_FORBIDDEN", [forbidden])
    for room, audience in (
        (teacher_room, {"teacher_id": school.seed.assignment.teacher_id}),
        (class_room, {"class_id": school.seed.class_.id}),
        (subject_room, {"subject_id": school.seed.subject.id}),
        (course_room, {"course_id": school.seed.course.id}),
    ):
        await _rule(school, "ROOM_FORBIDDEN", [room], audience=audience)
    await db_session.commit()

    response = await _get(async_client)

    assert response.status_code == 200
    free = _free_by_room(response.json())
    assert free["Sala Reservada"] == [("09:00", "10:00"), ("11:00", "13:00")]
    assert "Sala Interdita" not in free
    for name in (
        "Sala Proibida ao Professor",
        "Sala Proibida à Turma",
        "Sala Proibida à Disciplina",
        "Sala Proibida ao Curso",
    ):
        assert free[name] == [("09:00", "13:00")]


async def test_a_lesson_in_summer_time_is_busy_in_the_school_local_hours(
    async_client, db_session, monkeypatch
):
    from app.services import grid_version_service

    summer_day = date(2026, 10, 19)

    async def _today(db, organization_id):
        return summer_day

    monkeypatch.setattr(grid_version_service, "school_today", _today)
    school = await seed_school(db_session, "summer")
    await _settings(school)
    start = datetime.combine(summer_day, time(10), tzinfo=ZoneInfo("Europe/Lisbon")).astimezone(UTC)
    await add_lesson(
        db_session,
        school.seed,
        school.version,
        stable_key="summer-time",
        school_date=summer_day,
        start=start,
        end=start + timedelta(minutes=60),
        credit_minutes=60,
        room_id=school.seed.room.id,
        assignment_id=school.seed.assignment.id,
    )
    await db_session.commit()

    response = await _get(async_client, day=summer_day)

    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "OPEN"
    assert _free_by_room(body)["Sala"] == [("09:00", "10:00"), ("11:00", "13:00")]


async def test_a_superseded_lesson_does_not_block_the_room_and_internship_is_not_a_holiday(
    async_client, db_session
):
    school = await seed_school(db_session, "oldver")
    await _settings(school)
    old = await add_version(db_session, school.seed, status="SUPERSEDED", digest="b" * 64)
    start = datetime.combine(TODAY, time(9), tzinfo=UTC)
    await add_lesson(
        db_session,
        school.seed,
        old,
        stable_key="old-version",
        school_date=TODAY,
        start=start,
        end=start + timedelta(minutes=60),
        credit_minutes=60,
        room_id=school.seed.room.id,
        assignment_id=school.seed.assignment.id,
    )
    flow = models.SchoolCalendarEvent(
        organization_id=school.seed.organization.id,
        school_year_start_year=school.seed.year.start_date.year,
        name="Estágio Inventado",
        start_date=TODAY,
        end_date=TODAY,
        event_type=models.CalendarEventType.internship_flow,
        source=models.CalendarEventSource.manual,
    )
    db_session.add(flow)
    await db_session.flush()
    db_session.add(
        models.SchoolCalendarEventClass(
            organization_id=school.seed.organization.id,
            calendar_event_id=flow.id,
            class_id=school.seed.class_.id,
        )
    )
    await db_session.commit()

    response = await _get(async_client)

    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "OPEN"
    assert _free_by_room(body)["Sala"] == [("09:00", "13:00")]


async def test_cancelled_block_frees_its_room_and_substituted_log_without_block_keeps_the_lesson_room(
    async_client, db_session
):
    school = await seed_school(db_session, "cancel")
    await _settings(school)
    original_room = await school.room("Sala Original")
    cancelled_room = await school.room("Sala do Bloco Cancelado")
    no_block_room = await school.room("Sala Sem Bloco")
    substituted = await school.lesson(1, TODAY, 9, room=original_room)
    log = _log(school.seed, substituted.id, decision="SUBSTITUTED")
    unrelated = await school.lesson(2, TODAY, 10, room=no_block_room)
    db_session.add_all((log, _log(school.seed, unrelated.id, decision="SUBSTITUTED")))
    await db_session.flush()
    slot = await db_session.scalar(
        select(models.Timeslot).where(
            models.Timeslot.organization_id == school.seed.organization.id,
            models.Timeslot.day_of_week == TODAY.weekday(),
            models.Timeslot.start_time == time(9, 0),
        )
    )
    db_session.add(
        models.OperationalScheduleBlock(
            organization_id=school.seed.organization.id,
            origin_kind=models.OperationalBlockOrigin.V1,
            source_v1_lesson_log_id=log.id,
            substitute_curricular_assignment_id=school.seed.assignment.id,
            date=TODAY,
            timeslot_id=slot.id,
            room_id=cancelled_room.id,
            class_id=school.seed.class_.id,
            teacher_id=school.seed.assignment.teacher_id,
            subject_id=school.seed.subject.id,
            status=models.OperationalBlockStatus.CANCELLED,
            execution_status=models.OperationalBlockExecutionStatus.CANCELLED,
        )
    )
    await db_session.commit()

    response = await _get(async_client)

    assert response.status_code == 200
    free = _free_by_room(response.json())
    assert free["Sala do Bloco Cancelado"] == [("09:00", "13:00")]
    assert free["Sala Original"] == [("10:00", "13:00")]
    assert free["Sala Sem Bloco"] == [("09:00", "10:00"), ("11:00", "13:00")]


async def test_a_second_grid_version_inside_the_window_changes_the_hours_from_its_date(
    async_client, db_session
):
    school = await seed_school(db_session, "gridsecond")
    await _settings(school)
    org = school.seed.organization.id
    building = models.SchoolBuilding(
        organization_id=org,
        name="Edifício das Versões",
        code="EV",
        has_own_grid=True,
        sort_order=1,
    )
    db_session.add(building)
    await db_session.flush()
    for effective, hour in ((date(2026, 8, 1), 9), (date(2026, 11, 16), 10)):
        grid_version = models.GridVersion(
            organization_id=org,
            building_id=building.id,
            effective_date=effective,
            state=models.GridVersionState.ACTIVE,
        )
        db_session.add(grid_version)
        await db_session.flush()
        db_session.add_all(
            models.Timeslot(
                organization_id=org,
                grid_version_id=grid_version.id,
                day_of_week=day,
                start_time=time(hour),
                end_time=time(hour + 1),
            )
            for day in range(5)
        )
    await _room(school, "Sala das Versões", building_id=building.id)
    await db_session.commit()

    before = await _get(async_client, day=date(2026, 11, 13))
    starts = await _get(async_client, day=date(2026, 11, 16))
    after = await _get(async_client, day=date(2026, 11, 17))

    assert [response.status_code for response in (before, starts, after)] == [200, 200, 200]
    for body, free in (
        (before.json(), [("09:00", "10:00")]),
        (starts.json(), [("10:00", "11:00")]),
        (after.json(), [("10:00", "11:00")]),
    ):
        assert _free_by_room(body)["Sala das Versões"] == free


async def test_only_active_rooms_of_buildings_with_own_grid_are_listed(async_client, db_session):
    school = await seed_school(db_session, "build")
    await _settings(school)
    await _room(school, "Sala Arquivada", archived=True)
    second = await _building_with_grid(school, "Edifício 2", "E2", 1, ((14, 15),))
    second_room = await _room(
        school,
        "Sala 2",
        building_id=second.id,
        capacity=20,
        computers=5,
    )
    await _room(school, "Sala 10", building_id=second.id)
    without_grid = models.SchoolBuilding(
        organization_id=school.seed.organization.id,
        name="Anexo Sem Grelha",
        code="ANX",
        has_own_grid=False,
        sort_order=2,
    )
    db_session.add(without_grid)
    await db_session.flush()
    await _room(school, "Sala Anexo", building_id=without_grid.id)
    await db_session.commit()

    response = await _get(async_client)

    assert response.status_code == 200
    body = response.json()
    assert [building["name"] for building in body["buildings"]] == ["Edifício 1", "Edifício 2"]
    second_rooms = body["buildings"][1]["rooms"]
    assert [room["name"] for room in second_rooms] == ["Sala 2", "Sala 10"]
    assert second_rooms[0] == {
        "name": "Sala 2",
        "capacity": 20,
        "computers": 5,
        "free": [{"start_time": "14:00", "end_time": "15:00"}],
    }
    all_names = {room["name"] for building in body["buildings"] for room in building["rooms"]}
    assert "Sala Arquivada" not in all_names
    assert "Sala Anexo" not in all_names
    assert "Anexo Sem Grelha" not in {building["name"] for building in body["buildings"]}
    assert second_room.id > 0


async def test_a_holiday_and_a_day_without_grid_hours_are_no_lessons(
    async_client, db_session, monkeypatch
):
    school = await seed_school(db_session, "holiday")
    await _settings(school)
    db_session.add(
        models.SchoolCalendarEvent(
            organization_id=school.seed.organization.id,
            school_year_start_year=school.seed.year.start_date.year,
            name="Feriado Inventado",
            start_date=TODAY,
            end_date=TODAY,
            event_type=models.CalendarEventType.national_holiday,
            source=models.CalendarEventSource.manual,
        )
    )
    await db_session.commit()

    holiday = await _get(async_client)
    weekend = await _get(async_client, day=date(2026, 11, 14))

    for response in (holiday, weekend):
        assert response.status_code == 200
        body = response.json()
        assert body["state"] == "NO_LESSONS"
        assert body["buildings"] == []

    from app.services import grid_version_service

    async def _outside(db, organization_id):
        return date(2027, 8, 2)

    monkeypatch.setattr(grid_version_service, "school_today", _outside)
    outside_year = await _get(async_client)
    assert outside_year.status_code == 200
    assert outside_year.json()["state"] == "NO_LESSONS"
    assert outside_year.json()["buildings"] == []


async def test_without_a_published_schedule_the_page_says_no_schedule(async_client, db_session):
    seed = await seed_v1_assignment(db_session)
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            free_rooms_enabled=True,
            free_rooms_token=TOKEN,
        )
    )
    await db_session.commit()

    no_hours = await _get(async_client)
    assert no_hours.status_code == 200
    assert no_hours.json()["state"] == "NO_LESSONS"
    assert no_hours.json()["buildings"] == []

    db_session.add(
        models.Timeslot(
            organization_id=seed.organization.id,
            day_of_week=TODAY.weekday(),
            start_time=time(9),
            end_time=time(10),
        )
    )
    await db_session.commit()
    no_schedule = await _get(async_client)

    assert no_schedule.status_code == 200
    assert no_schedule.json()["state"] == "NO_SCHEDULE"
    assert no_schedule.json()["buildings"] == []


async def test_day_is_today_by_default_and_only_today_to_fourteen_days_ahead(
    async_client, db_session
):
    school = await seed_school(db_session, "days")
    await _settings(school)
    await db_session.commit()

    default = await _get(async_client)
    first = await _get(async_client, day=TODAY)
    last = await _get(async_client, day=LAST_DAY)
    before = await _get(async_client, day=date(2026, 11, 8))
    after = await _get(async_client, day=date(2026, 11, 24))

    assert [response.status_code for response in (default, first, last)] == [200, 200, 200]
    assert default.json()["day"] == "2026-11-09"
    assert default.json()["today"] == "2026-11-09"
    assert default.json()["last_day"] == "2026-11-23"
    for response in (before, after):
        assert response.status_code == 422
        detail = response.json()["detail"]
        assert {"code": detail["code"], "message": detail["message"]} == DAY_OUTSIDE


async def test_the_answer_carries_no_teacher_class_subject_group_name_or_id_key(
    async_client, db_session
):
    school = await seed_school(db_session, "privacy")
    await _settings(school)
    room = await school.room("Sala Pública")
    lesson = await school.lesson(1, TODAY, 9, room=room)
    log = _log(school.seed, lesson.id, decision="SUBSTITUTED")
    db_session.add(log)
    await db_session.flush()
    teacher_name = "Professor Secreto Inventado"
    class_name = "Turma Secreta Inventada"
    subject_name = "Disciplina Secreta Inventada"
    group_name = "Grupo Secreto Inventado"
    school.seed.class_.name = class_name
    school.seed.subject.name = subject_name
    await db_session.flush()
    membership = await db_session.get(models.OrganizationMembership, school.seed.membership.id)
    membership.organization_display_name = teacher_name
    await db_session.flush()
    slot = await db_session.scalar(
        select(models.Timeslot).where(
            models.Timeslot.organization_id == school.seed.organization.id,
            models.Timeslot.day_of_week == TODAY.weekday(),
            models.Timeslot.start_time == time(9, 0),
        )
    )
    substitute_room = await school.room("Sala Substituta")
    db_session.add(
        models.OperationalScheduleBlock(
            organization_id=school.seed.organization.id,
            origin_kind=models.OperationalBlockOrigin.V1,
            source_v1_lesson_log_id=log.id,
            substitute_curricular_assignment_id=school.seed.assignment.id,
            date=TODAY,
            timeslot_id=slot.id,
            room_id=substitute_room.id,
            class_id=school.seed.class_.id,
            teacher_id=school.seed.assignment.teacher_id,
            subject_id=school.seed.subject.id,
            status=models.OperationalBlockStatus.ACTIVE,
            execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
        )
    )
    group = models.StudentGroup(
        organization_id=school.seed.organization.id,
        name=group_name,
        teacher_id=school.seed.assignment.teacher_id,
        room_id=room.id,
        weekly_minutes=60,
        lessons_per_day=1,
        class_count=0,
    )
    db_session.add(group)
    await db_session.flush()
    db_session.add(
        SchedulerGroupLessonV1(
            organization_id=school.seed.organization.id,
            school_year_id=school.seed.year.id,
            version_id=school.version.id,
            group_id=group.id,
            stable_key="g-privacy",
            teacher_id=school.seed.assignment.teacher_id,
            room_id=room.id,
            starts_at=datetime.combine(TODAY, time(10), tzinfo=UTC),
            ends_at=datetime.combine(TODAY, time(11), tzinfo=UTC),
        )
    )
    await db_session.commit()

    response = await _get(async_client)

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"school_name", "today", "last_day", "day", "state", "buildings"}
    assert [key for key in _keys(body) if key.endswith("id")] == []
    for secret in (teacher_name, class_name, subject_name, group_name):
        assert secret not in response.text


async def test_another_school_rooms_never_appear(async_client, db_session):
    school_a = await seed_school(db_session, "iso_a")
    school_b = await seed_school(db_session, "iso_b")
    await _settings(school_a)
    await _settings(school_b, token=OTHER_TOKEN)
    school_b.seed.organization.name = "Escola Inimiga Inventada"
    forbidden_building = await _building_with_grid(
        school_b, "Pavilhão Inimigo", "INIM", 5, ((9, 10),)
    )
    await _room(school_b, "Sala Inimiga", building_id=forbidden_building.id)
    await school_b.lesson(1, TODAY, 9, room=school_b.seed.room)
    await db_session.commit()

    response = await _get(async_client, token=TOKEN)

    assert response.status_code == 200
    assert response.json()["school_name"] == school_a.seed.organization.name
    assert "Escola Inimiga Inventada" not in response.text
    assert "Pavilhão Inimigo" not in response.text
    assert "Sala Inimiga" not in response.text
    all_rooms = {
        room["name"] for building in response.json()["buildings"] for room in building["rooms"]
    }
    assert all_rooms == {"Sala"}


async def test_the_two_public_links_do_not_open_each_other(async_client, db_session):
    school = await seed_school(db_session, "links")
    await _settings(school, public_token=PUBLIC_TOKEN)
    await db_session.commit()

    free_with_public = await _get(async_client, token=PUBLIC_TOKEN)
    public_with_free = await async_client.get(f"{API}/public/timetables/{TOKEN}")
    free_with_free = await _get(async_client, token=TOKEN)
    public_with_public = await async_client.get(f"{API}/public/timetables/{PUBLIC_TOKEN}")

    assert free_with_public.status_code == 404
    assert free_with_public.json()["detail"]["code"] == "free_rooms_unavailable"
    assert public_with_free.status_code == 404
    assert public_with_free.json()["detail"]["code"] == "public_timetable_unavailable"
    assert free_with_free.status_code == 200
    assert public_with_public.status_code == 200


async def test_free_rooms_page_is_not_held_to_the_default_hourly_limit(
    async_client, db_session, enabled_rate_limiter
):
    school = await seed_school(db_session, "rate")
    await _settings(school)
    await db_session.commit()

    statuses = [(await _get(async_client)).status_code for _ in range(60)]

    assert statuses == [200] * 60


# ---------------------------------------------------------------- settings


async def _org_settings(db_session) -> None:
    organization = await db_session.scalar(
        select(models.Organization).where(models.Organization.clerk_org_id == "org_test_001")
    )
    db_session.add(models.OrganizationSettings(organization_id=organization.id))
    await db_session.commit()


async def _state_events(db_session) -> int:
    return await db_session.scalar(select(func.count(models.SchedulerStateVersionEvent.id)))


async def test_free_rooms_settings_start_off_and_keep_their_own_link(
    async_client, db_session, clerk_admin_headers
):
    await _org_settings(db_session)

    initial = await async_client.get(SETTINGS_ENDPOINT, headers=clerk_admin_headers)
    assert initial.status_code == 200
    assert initial.json() == {"enabled": False, "token": None}

    enabled = await async_client.put(
        SETTINGS_ENDPOINT, json={"enabled": True}, headers=clerk_admin_headers
    )
    assert enabled.status_code == 200
    token = enabled.json()["token"]
    assert enabled.json()["enabled"] is True
    assert len(token) == 22

    disabled = await async_client.put(
        SETTINGS_ENDPOINT, json={"enabled": False}, headers=clerk_admin_headers
    )
    assert disabled.json() == {"enabled": False, "token": token}
    again = await async_client.put(
        SETTINGS_ENDPOINT, json={"enabled": True}, headers=clerk_admin_headers
    )
    assert again.json() == {"enabled": True, "token": token}


async def test_regenerating_the_free_rooms_link_kills_the_old_one(
    async_client, db_session, clerk_admin_headers
):
    await _org_settings(db_session)
    first = (
        await async_client.put(
            SETTINGS_ENDPOINT, json={"enabled": True}, headers=clerk_admin_headers
        )
    ).json()["token"]
    assert (await _get(async_client, token=first)).status_code == 200

    regenerated = await async_client.post(SETTINGS_REGENERATE, headers=clerk_admin_headers)

    assert regenerated.status_code == 200
    second = regenerated.json()["token"]
    assert regenerated.json()["enabled"] is True
    assert len(second) == 22
    assert second != first
    old = await _get(async_client, token=first)
    assert old.status_code == 404
    assert old.json()["detail"]["code"] == "free_rooms_unavailable"
    assert (await _get(async_client, token=second)).status_code == 200


async def test_free_rooms_switch_is_not_scheduler_state(
    async_client, db_session, clerk_admin_headers
):
    await _org_settings(db_session)
    before = await _state_events(db_session)

    responses = [
        await async_client.put(
            SETTINGS_ENDPOINT, json={"enabled": True}, headers=clerk_admin_headers
        ),
        await async_client.post(SETTINGS_REGENERATE, headers=clerk_admin_headers),
        await async_client.put(
            SETTINGS_ENDPOINT, json={"enabled": False}, headers=clerk_admin_headers
        ),
    ]

    assert [response.status_code for response in responses] == [200, 200, 200]
    assert await _state_events(db_session) == before


async def test_free_rooms_settings_are_admin_only_and_strict(
    async_client, db_session, clerk_admin_headers, clerk_teacher_headers
):
    await _org_settings(db_session)

    assert (await async_client.get(SETTINGS_ENDPOINT)).status_code == 401
    assert (
        await async_client.get(SETTINGS_ENDPOINT, headers=clerk_teacher_headers)
    ).status_code == 403
    teacher_write = await async_client.put(
        SETTINGS_ENDPOINT, json={"enabled": True}, headers=clerk_teacher_headers
    )
    assert teacher_write.status_code == 403
    assert (
        await async_client.post(SETTINGS_REGENERATE, headers=clerk_teacher_headers)
    ).status_code == 403
    invalid = await async_client.put(
        SETTINGS_ENDPOINT, json={"enabled": "yes"}, headers=clerk_admin_headers
    )
    assert invalid.status_code == 422

    unchanged = await async_client.get(SETTINGS_ENDPOINT, headers=clerk_admin_headers)
    assert unchanged.json() == {"enabled": False, "token": None}


async def test_deactivating_the_school_turns_the_free_rooms_link_off(
    async_client, db_session, runtime_db_session
):
    school = await seed_school(db_session, "deact")
    await _settings(school)
    await db_session.commit()
    assert (await _get(async_client)).status_code == 200

    await runtime_db_session.execute(
        text("SELECT app_security.deactivate_organization(:clerk_org_id)"),
        {"clerk_org_id": "deact_org"},
    )
    await runtime_db_session.commit()

    response = await _get(async_client)
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "free_rooms_unavailable"
    enabled = await db_session.scalar(
        select(models.OrganizationSettings.free_rooms_enabled)
        .where(models.OrganizationSettings.organization_id == school.seed.organization.id)
        .execution_options(populate_existing=True)
    )
    assert enabled is False
