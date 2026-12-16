"""External codes (F1-D14..D16, R14): class, subject, room and the class-subject override.

A school may record the code its other system uses. Two schools can use the same code,
one school cannot give a class or a room the same code twice, and editing only a code
never counts as a planning change.
"""

from unittest.mock import AsyncMock

import pytest
from factories import API, _setup_course_class_subject
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import models
from app.services import class_service, room_service, subject_service
from tests._support.db_fixtures import create_org_and_user, get_school_room_type_id

CODE_IN_USE = "external_code_in_use"


async def _new_class(client: AsyncClient, headers: dict, course_id: int, **extra):
    return await client.post(
        f"{API}/courses/{course_id}/classes",
        json={"name": "Turma", "grade_level": 10, "start_year": 2025, "end_year": 2028, **extra},
        headers=headers,
    )


async def test_a_class_room_and_subject_keep_their_code_and_blank_saves_null(
    async_client: AsyncClient, clerk_admin_headers: dict
):
    ctx = await _setup_course_class_subject(async_client, clerk_admin_headers)
    created = await _new_class(
        async_client, clerk_admin_headers, ctx["course_id"], external_code="  10ABC-G01 "
    )
    assert created.json()["external_code"] == "10ABC-G01"

    blank = await async_client.patch(
        f"{API}/courses/{ctx['course_id']}/classes/{created.json()['id']}",
        json={"external_code": "   "},
        headers=clerk_admin_headers,
    )
    assert blank.json()["external_code"] is None

    room = await async_client.post(
        f"{API}/rooms/", json={"name": "S1", "external_code": "SALA1"}, headers=clerk_admin_headers
    )
    assert room.json()["external_code"] == "SALA1"
    subject = await async_client.patch(
        f"{API}/subjects/{ctx['subject_id']}",
        json={"external_code": "PRG"},
        headers=clerk_admin_headers,
    )
    assert subject.json()["external_code"] == "PRG"


async def test_the_class_detail_and_progress_responses_carry_the_class_code(
    async_client: AsyncClient, clerk_admin_headers: dict
):
    ctx = await _setup_course_class_subject(async_client, clerk_admin_headers)
    url = f"{API}/classes/{ctx['class_id']}"
    await async_client.patch(
        f"{API}/courses/{ctx['course_id']}/classes/{ctx['class_id']}",
        json={"external_code": "10ABC-G01"},
        headers=clerk_admin_headers,
    )

    detail = await async_client.get(url, headers=clerk_admin_headers)
    listed = await async_client.get(f"{url}/subjects", headers=clerk_admin_headers)
    module_id = listed.json()["subjects"][0]["modules"][0]["id"]
    progress = await async_client.patch(
        f"{url}/progress",
        json={"progress": [{"module_id": module_id, "hours_completed": 0}]},
        headers=clerk_admin_headers,
    )

    assert detail.json()["external_code"] == "10ABC-G01"
    assert progress.json()["external_code"] == "10ABC-G01"


async def test_a_duplicate_class_code_in_one_school_is_a_conflict(
    async_client: AsyncClient, clerk_admin_headers: dict
):
    ctx = await _setup_course_class_subject(async_client, clerk_admin_headers)
    first = await _new_class(
        async_client, clerk_admin_headers, ctx["course_id"], external_code="A1"
    )
    assert first.status_code == 200

    duplicate = await _new_class(
        async_client, clerk_admin_headers, ctx["course_id"], name="Outra", external_code="A1"
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"]["code"] == CODE_IN_USE

    other = await _new_class(async_client, clerk_admin_headers, ctx["course_id"], name="Terceira")
    clash = await async_client.patch(
        f"{API}/courses/{ctx['course_id']}/classes/{other.json()['id']}",
        json={"external_code": "A1"},
        headers=clerk_admin_headers,
    )
    assert clash.status_code == 409
    assert clash.json()["detail"]["code"] == CODE_IN_USE


async def test_a_duplicate_room_code_is_a_conflict_and_a_subject_code_is_not(
    async_client: AsyncClient, clerk_admin_headers: dict
):
    body = {"name": "Sala", "external_code": "R1"}
    assert (
        await async_client.post(f"{API}/rooms/", json=body, headers=clerk_admin_headers)
    ).status_code == 200
    duplicate = await async_client.post(
        f"{API}/rooms/", json={**body, "name": "Outra"}, headers=clerk_admin_headers
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"]["code"] == CODE_IN_USE

    for name in ("Matemática", "Física"):
        shared = await async_client.post(
            f"{API}/subjects/",
            json={"name": name, "external_code": "MAT"},
            headers=clerk_admin_headers,
        )
        assert shared.status_code == 200


async def test_the_class_subject_code_overrides_the_subject_code_for_one_class(
    async_client: AsyncClient, clerk_admin_headers: dict
):
    ctx = await _setup_course_class_subject(async_client, clerk_admin_headers)
    await async_client.patch(
        f"{API}/subjects/{ctx['subject_id']}",
        json={"external_code": "PRG"},
        headers=clerk_admin_headers,
    )
    url = f"{API}/classes/{ctx['class_id']}/subjects/{ctx['subject_id']}"

    saved = await async_client.patch(
        url, json={"external_code": "PRG-X"}, headers=clerk_admin_headers
    )
    row = saved.json()["subjects"][0]
    assert (row["external_code"], row["subject_external_code"]) == ("PRG-X", "PRG")

    cleared = await async_client.patch(url, json={"external_code": ""}, headers=clerk_admin_headers)
    row = cleared.json()["subjects"][0]
    assert (row["external_code"], row["subject_external_code"]) == (None, "PRG")


async def test_two_schools_can_use_the_same_codes(db_session):
    first, _ = await create_org_and_user(db_session, clerk_user_id="ec-a", clerk_org_id="ec-org-a")
    second, _ = await create_org_and_user(db_session, clerk_user_id="ec-b", clerk_org_id="ec-org-b")
    for org in (first, second):
        db_session.add(
            models.Room(
                organization_id=org.id,
                name="Sala",
                external_code="SALA1",
                room_type_id=await get_school_room_type_id(db_session, org.id, "Normal"),
            )
        )
    await db_session.flush()

    codes = (
        await db_session.scalars(
            select(models.Room.external_code).where(models.Room.external_code == "SALA1")
        )
    ).all()
    assert len(codes) == 2


async def test_the_database_refuses_blank_codes_and_a_restored_duplicate(db_session):
    org, _ = await create_org_and_user(db_session, clerk_user_id="ec-c", clerk_org_id="ec-org-c")
    normal = await get_school_room_type_id(db_session, org.id, "Normal")

    def room(**values):
        return models.Room(organization_id=org.id, name="Sala", room_type_id=normal, **values)

    archived = room(external_code="OLD", is_archived=True)
    db_session.add_all([archived, room(external_code="OLD")])
    await db_session.flush()  # an archived row does not hold its code

    archived.is_archived = False  # restoring it now clashes with the live room
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()

    db_session.add(room(external_code="  "))
    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_editing_only_a_code_is_not_a_planning_change(
    async_client: AsyncClient, clerk_admin_headers: dict, monkeypatch
):
    ctx = await _setup_course_class_subject(async_client, clerk_admin_headers)
    room = await async_client.post(f"{API}/rooms/", json={"name": "S"}, headers=clerk_admin_headers)
    recorded = AsyncMock()
    for service in (class_service, room_service, subject_service):
        monkeypatch.setattr(service, "record_scheduler_change", recorded)

    course = ctx["course_id"]
    responses = [
        await async_client.patch(
            f"{API}/courses/{course}/classes/{ctx['class_id']}",
            json={"external_code": "T1"},
            headers=clerk_admin_headers,
        ),
        await async_client.patch(
            f"{API}/rooms/{room.json()['id']}",
            json={"external_code": "R9"},
            headers=clerk_admin_headers,
        ),
        await async_client.patch(
            f"{API}/subjects/{ctx['subject_id']}",
            json={"external_code": "S9"},
            headers=clerk_admin_headers,
        ),
        await async_client.patch(
            f"{API}/classes/{ctx['class_id']}/subjects/{ctx['subject_id']}",
            json={"external_code": "L9"},
            headers=clerk_admin_headers,
        ),
    ]

    assert [r.status_code for r in responses] == [200, 200, 200, 200]
    recorded.assert_not_awaited()
