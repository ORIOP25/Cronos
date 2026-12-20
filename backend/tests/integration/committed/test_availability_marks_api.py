"""School availability marks through the API and the grid regeneration (S3a)."""

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app import models
from app.config import settings
from tests._support.db_fixtures import create_teacher_profile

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
    }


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
