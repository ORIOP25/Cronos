"""School availability marks through the API and the grid regeneration (S3a)."""

from datetime import date, time
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app import models, schemas
from app.config import settings
from app.schemas import TeacherAvailabilityRead
from app.services import timeslot_service
from tests._support.db_fixtures import (
    create_teacher_profile,
    create_teacher_user,
    seed_building,
)

pytestmark = pytest.mark.postgresql

API = settings.API_V1_STR
ADMIN_CLERK_ORG_ID = "org_test_001"


async def _org_id(db_session) -> int:
    return await db_session.scalar(
        select(models.Organization.id).where(models.Organization.clerk_org_id == ADMIN_CLERK_ORG_ID)
    )


async def _regenerate(client: AsyncClient, headers: dict, days: list[int]) -> list[dict]:
    assert (
        await client.post(
            f"{API}/school/settings/",
            json={"school_start_date": "2025-09-01", "school_hard_end_date": "2026-07-31"},
            headers=headers,
        )
    ).status_code == 200
    response = await client.post(
        f"{API}/school/grid-settings/regenerate",
        json={
            "grid_settings": {},
            "timeslots": {
                "start_time": "08:00",
                "end_time": "10:00",
                "slot_duration_minutes": 50,
                "break_duration_minutes": 10,
                "days_of_week": days,
            },
        },
        headers=headers,
    )
    assert response.status_code == 200
    return (await client.get(f"{API}/timeslots/", headers=headers)).json()


async def _teacher(db_session, name: str) -> models.Teacher:
    teacher = await create_teacher_profile(
        db_session, organization_id=await _org_id(db_session), name=name
    )
    await db_session.commit()
    return teacher


async def _put_teacher(client, headers, teacher_id: int, body: dict):
    return await client.put(f"{API}/teachers/{teacher_id}/availability", json=body, headers=headers)


async def _class(db_session, name: str) -> models.Class:
    organization_id = await _org_id(db_session)
    course = models.Course(
        name=f"Curso {name}",
        abbreviation=f"C{uuid4().hex[:5].upper()}",
        organization_id=organization_id,
    )
    db_session.add(course)
    await db_session.flush()
    klass = models.Class(
        name=name,
        size=20,
        start_year=2025,
        end_year=2028,
        grade_level=10,
        course_id=course.id,
        organization_id=organization_id,
    )
    db_session.add(klass)
    await db_session.commit()
    return klass


async def test_teacher_grid_round_trips_weeks_alternation_and_lunch(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    blocks = await _regenerate(async_client, clerk_admin_headers, [0, 1])
    teacher = await _teacher(db_session, "Round Trip")
    ids = [block["id"] for block in blocks]
    body = {
        "alternation_start": "2025-09-01",
        "slots": [
            {"timeslot_id": ids[0], "week": 1, "score": 2},
            {"timeslot_id": ids[0], "week": 2, "score": 0},
            {"timeslot_id": ids[1], "week": 1, "score": 3},
        ],
        "lunch": [{"weekday": 0, "week": 1, "start_time": "12:30:00"}],
    }

    saved = await _put_teacher(async_client, clerk_admin_headers, teacher.id, body)
    read = await async_client.get(
        f"{API}/teachers/{teacher.id}/availability", headers=clerk_admin_headers
    )

    assert saved.status_code == 200
    assert read.json() == {
        "submitted": True,
        "alternation_start": "2025-09-01",
        "slots": [
            {"timeslot_id": ids[0], "week": 1, "score": 2},
            {"timeslot_id": ids[1], "week": 1, "score": 3},
            {"timeslot_id": ids[0], "week": 2, "score": 0},
        ],
        "lunch": body["lunch"],
        "lunch_window_start": None,
        "lunch_window_end": None,
        "lunch_min_duration_minutes": None,
    }


async def test_a_teacher_that_never_saved_is_not_submitted_and_has_no_rows(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    await _regenerate(async_client, clerk_admin_headers, [0, 1])
    teacher = await _teacher(db_session, "Never Saved")

    read = await async_client.get(
        f"{API}/teachers/{teacher.id}/availability", headers=clerk_admin_headers
    )

    assert read.json() == {
        "submitted": False,
        "alternation_start": None,
        "slots": [],
        "lunch": [],
        "lunch_window_start": None,
        "lunch_window_end": None,
        "lunch_min_duration_minutes": None,
    }


async def test_teacher_self_service_reads_the_school_lunch_rule(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    await _regenerate(async_client, clerk_admin_headers, [0])
    saved = await async_client.post(
        f"{API}/school/grid-settings/",
        json={
            "lunch_window_start": "12:00",
            "lunch_window_end": "14:00",
            "lunch_min_duration_minutes": 60,
        },
        headers=clerk_admin_headers,
    )
    assert saved.status_code == 200
    teacher = await _teacher(db_session, "Lunch Rule")
    clerk_user_id = f"teacher_lunch_{uuid4().hex[:8]}"
    await create_teacher_user(
        db_session,
        clerk_user_id=clerk_user_id,
        email=f"{clerk_user_id}@escola.pt",
        org_id=await _org_id(db_session),
        teacher_id=teacher.id,
    )
    await db_session.commit()

    read = await async_client.get(
        f"{API}/teachers/me/availability",
        headers={"Authorization": f"Bearer test_{clerk_user_id}"},
    )

    assert read.status_code == 200
    data = read.json()
    assert data["lunch_window_start"] == "12:00:00"
    assert data["lunch_window_end"] == "14:00:00"
    assert data["lunch_min_duration_minutes"] == 60


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param({"slots": [{"timeslot_id": 0, "score": 1}]}, id="neutro"),
        pytest.param({"slots": [{"timeslot_id": 0, "score": -1}]}, id="impossivel"),
        pytest.param({"slots": [{"timeslot_id": 0, "week": 2, "score": 2}]}, id="week2-off"),
        pytest.param({"lunch": [{"weekday": 0, "week": 2, "start_time": "12:00"}]}, id="lunch2"),
    ],
)
async def test_teacher_put_rejects_retired_scores_and_week_two_without_alternation(
    extra, async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    blocks = await _regenerate(async_client, clerk_admin_headers, [0, 1])
    teacher = await _teacher(db_session, "Rejected")
    body = {"slots": [], **extra}
    for slot in body["slots"]:
        slot["timeslot_id"] = blocks[0]["id"]

    response = await _put_teacher(async_client, clerk_admin_headers, teacher.id, body)

    assert response.status_code == 422
    stored = await async_client.get(
        f"{API}/teachers/{teacher.id}/availability", headers=clerk_admin_headers
    )
    assert stored.json()["submitted"] is False


async def test_class_grid_round_trips_and_refuses_cargos_and_retired_scores(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    blocks = await _regenerate(async_client, clerk_admin_headers, [0, 1])
    organization_id = await _org_id(db_session)
    course = models.Course(name="Curso Marks", abbreviation="CMK", organization_id=organization_id)
    db_session.add(course)
    await db_session.flush()
    klass = models.Class(
        name="10A",
        size=20,
        start_year=2025,
        end_year=2028,
        grade_level=10,
        course_id=course.id,
        organization_id=organization_id,
    )
    db_session.add(klass)
    await db_session.commit()
    url = f"{API}/classes/{klass.id}/availability"
    first, second = blocks[0]["id"], blocks[1]["id"]

    for bad in (3, 1, -1):
        rejected = await async_client.put(
            url,
            json={"slots": [{"timeslot_id": first, "score": bad}]},
            headers=clerk_admin_headers,
        )
        assert rejected.status_code == 422
    before = await async_client.get(url, headers=clerk_admin_headers)
    assert before.json() == {"submitted": False, "slots": []}

    saved = await async_client.put(
        url,
        json={"slots": [{"timeslot_id": first, "score": 2}, {"timeslot_id": second, "score": 0}]},
        headers=clerk_admin_headers,
    )
    after = await async_client.get(url, headers=clerk_admin_headers)

    assert saved.status_code == 200
    assert after.json() == {
        "submitted": True,
        "slots": [{"timeslot_id": first, "score": 2}, {"timeslot_id": second, "score": 0}],
    }


async def test_a_new_timeslot_gets_the_mark_neutro_would_have_given(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    blocks = await _regenerate(async_client, clerk_admin_headers, [0, 1])
    lessons = await _teacher(db_session, "Has Aulas")
    additional = await _teacher(db_session, "Only Adicionais")
    free = await _teacher(db_session, "Not Submitted")
    first = blocks[0]["id"]
    for teacher, score in ((lessons, 2), (additional, 0)):
        saved = await _put_teacher(
            async_client,
            clerk_admin_headers,
            teacher.id,
            {"slots": [{"timeslot_id": first, "score": score}]},
        )
        assert saved.status_code == 200

    grown = await _regenerate(async_client, clerk_admin_headers, [0, 1, 2])

    by_id = {block["id"]: block for block in grown}
    new_ids = {block["id"] for block in grown if block["day_of_week"] == 2}
    assert new_ids

    async def marks(teacher_id: int) -> dict[int, int]:
        read = await async_client.get(
            f"{API}/teachers/{teacher_id}/availability", headers=clerk_admin_headers
        )
        return {item["timeslot_id"]: item["score"] for item in read.json()["slots"]}

    lessons_marks = await marks(lessons.id)
    additional_marks = await marks(additional.id)
    assert {
        slot: score for slot, score in lessons_marks.items() if slot in new_ids
    } == dict.fromkeys(new_ids, 0)
    assert {
        slot: score for slot, score in additional_marks.items() if slot in new_ids
    } == dict.fromkeys(new_ids, 2)
    kept = [slot for slot, block in by_id.items() if block["day_of_week"] == 0][0]
    assert lessons_marks[kept] == 2
    assert additional_marks[kept] == 0
    assert await marks(free.id) == {}


async def _marks(client, headers, teacher_id: int) -> dict[tuple[int, int], int]:
    read = await client.get(f"{API}/teachers/{teacher_id}/availability", headers=headers)
    return {(i["timeslot_id"], i["week"]): i["score"] for i in read.json()["slots"]}


async def test_a_blank_old_block_stays_blank_and_alternating_weeks_get_their_own_mark(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    blocks = await _regenerate(async_client, clerk_admin_headers, [0, 1])
    first, second = blocks[0]["id"], blocks[1]["id"]
    alternating = await _teacher(db_session, "Alternating")
    plain = await _teacher(db_session, "Plain")
    saved = await _put_teacher(
        async_client,
        clerk_admin_headers,
        alternating.id,
        {
            "alternation_start": "2025-09-01",
            "slots": [
                {"timeslot_id": first, "week": 1, "score": 2},
                {"timeslot_id": first, "week": 2, "score": 0},
            ],
        },
    )
    assert saved.status_code == 200
    await _put_teacher(
        async_client,
        clerk_admin_headers,
        plain.id,
        {"slots": [{"timeslot_id": first, "score": 0}]},
    )

    grown = await _regenerate(async_client, clerk_admin_headers, [0, 1, 2])

    new_ids = {b["id"] for b in grown if b["day_of_week"] == 2}
    alt_marks = await _marks(async_client, clerk_admin_headers, alternating.id)
    plain_marks = await _marks(async_client, clerk_admin_headers, plain.id)
    # Week 1 has Aulas -> Adicionais; week 2 has only Adicionais -> Aulas.
    assert {alt_marks[(i, 1)] for i in new_ids} == {0}
    assert {alt_marks[(i, 2)] for i in new_ids} == {2}
    assert {plain_marks[(i, 1)] for i in new_ids} == {2}
    # The old block the teachers left blank is still blank.
    assert not any(key[0] == second for key in {**alt_marks, **plain_marks})


async def test_a_post_timeslot_gets_the_w25_mark_for_submitted_teachers(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    blocks = await _regenerate(async_client, clerk_admin_headers, [0, 1])
    first = blocks[0]["id"]
    lessons = await _teacher(db_session, "Post Aulas")
    free = await _teacher(db_session, "Post Free")
    klass = await _class(db_session, "Post Class")
    await _put_teacher(
        async_client,
        clerk_admin_headers,
        lessons.id,
        {"slots": [{"timeslot_id": first, "score": 2}]},
    )
    saved = await async_client.put(
        f"{API}/classes/{klass.id}/availability",
        json={"slots": [{"timeslot_id": first, "score": 2}]},
        headers=clerk_admin_headers,
    )
    assert saved.status_code == 200

    created = await timeslot_service.create_timeslot(
        db_session,
        schemas.TimeslotCreate(day_of_week=4, start_time=time(8, 0), end_time=time(8, 50)),
        organization_id=await _org_id(db_session),
    )
    await db_session.commit()

    assert (await _marks(async_client, clerk_admin_headers, lessons.id))[(created.id, 1)] == 0
    assert await _marks(async_client, clerk_admin_headers, free.id) == {}
    class_read = await async_client.get(
        f"{API}/classes/{klass.id}/availability", headers=clerk_admin_headers
    )
    class_marks = {item["timeslot_id"]: item["score"] for item in class_read.json()["slots"]}
    assert class_marks == {first: 2, created.id: 0}


async def _change_scopes(db_session, entity_type: str, entity_id: int) -> list:
    rows = await db_session.scalars(
        select(models.SchedulerStateVersionEvent.change_scope)
        .where(
            models.SchedulerStateVersionEvent.entity_type == entity_type,
            models.SchedulerStateVersionEvent.entity_id == str(entity_id),
        )
        .order_by(models.SchedulerStateVersionEvent.id)
    )
    return list(rows.all())


async def test_submitting_an_empty_grid_is_recorded_as_a_change(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    await _regenerate(async_client, clerk_admin_headers, [0, 1])
    teacher = await _teacher(db_session, "Empty Submit")
    klass = await _class(db_session, "W19")

    await _put_teacher(async_client, clerk_admin_headers, teacher.id, {"slots": []})
    await async_client.put(
        f"{API}/classes/{klass.id}/availability", json={"slots": []}, headers=clerk_admin_headers
    )

    for entity, entity_id in (
        ("TEACHER_AVAILABILITY", teacher.id),
        ("CLASS_AVAILABILITY", klass.id),
    ):
        scopes = await _change_scopes(db_session, entity, entity_id)
        assert scopes
        assert models.SchedulerStateChangeScope.NO_OP not in scopes


async def test_turning_alternation_off_removes_week_two_rows_of_every_version(
    async_client: AsyncClient, clerk_admin_headers: dict, db_session
):
    blocks = await _regenerate(async_client, clerk_admin_headers, [0, 1])
    teacher = await _teacher(db_session, "Alternation Off")
    teacher_id = teacher.id
    organization_id = await _org_id(db_session)
    polo = await seed_building(db_session, organization_id, name="Polo Alternância", code="PALT")
    future = models.GridVersion(
        organization_id=organization_id,
        building_id=polo.id,
        effective_date=date(2030, 1, 1),
        state=models.GridVersionState.ACTIVE,
    )
    db_session.add(future)
    await db_session.flush()
    other = models.Timeslot(
        organization_id=organization_id,
        grid_version_id=future.id,
        day_of_week=0,
        start_time=time(15, 0),
        end_time=time(15, 50),
    )
    db_session.add(other)
    await db_session.flush()
    await db_session.commit()
    await _put_teacher(
        async_client,
        clerk_admin_headers,
        teacher_id,
        {
            "alternation_start": "2025-09-01",
            "slots": [{"timeslot_id": blocks[0]["id"], "week": 2, "score": 2}],
            "lunch": [{"weekday": 0, "week": 2, "start_time": "12:00"}],
        },
    )
    db_session.add(
        models.Availability(
            organization_id=organization_id,
            teacher_id=teacher_id,
            timeslot_id=other.id,
            week=2,
            score=2,
        )
    )
    await db_session.commit()

    off = await _put_teacher(async_client, clerk_admin_headers, teacher_id, {"slots": []})
    read = await async_client.get(
        f"{API}/teachers/{teacher_id}/availability?on_date=2030-02-01",
        headers=clerk_admin_headers,
    )

    assert off.status_code == 200
    assert read.status_code == 200
    db_session.expire_all()
    leftovers = await db_session.scalars(
        select(models.Availability.id).where(
            models.Availability.teacher_id == teacher_id, models.Availability.week == 2
        )
    )
    assert list(leftovers.all()) == []
    lunch_leftovers = await db_session.scalars(
        select(models.TeacherLunchPreference.id).where(
            models.TeacherLunchPreference.teacher_id == teacher_id,
            models.TeacherLunchPreference.week == 2,
        )
    )
    assert list(lunch_leftovers.all()) == []


def test_the_read_model_never_rejects_stored_week_two_rows():
    read = TeacherAvailabilityRead(
        submitted=True, slots=[{"timeslot_id": 1, "week": 2, "score": 2}], alternation_start=None
    )
    assert read.slots[0].week == 2
