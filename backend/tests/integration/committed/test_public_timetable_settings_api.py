from sqlalchemy import func, select

from app import models

ENDPOINT = "/api/v1/school/settings/public-timetable"
REGENERATE = f"{ENDPOINT}/regenerate"
TOKEN_LENGTH = 22


async def _org_settings(db_session) -> None:
    organization = await db_session.scalar(
        select(models.Organization).where(models.Organization.clerk_org_id == "org_test_001")
    )
    db_session.add(models.OrganizationSettings(organization_id=organization.id))
    await db_session.commit()


async def _state_events(db_session) -> int:
    return await db_session.scalar(select(func.count(models.SchedulerStateVersionEvent.id)))


async def test_public_timetable_starts_off_and_keeps_its_link_when_turned_back_on(
    async_client, db_session, clerk_admin_headers
):
    await _org_settings(db_session)

    initial = await async_client.get(ENDPOINT, headers=clerk_admin_headers)
    assert initial.status_code == 200
    assert initial.json() == {"enabled": False, "token": None}

    enabled = await async_client.put(ENDPOINT, json={"enabled": True}, headers=clerk_admin_headers)
    assert enabled.status_code == 200
    token = enabled.json()["token"]
    assert enabled.json()["enabled"] is True
    assert len(token) == TOKEN_LENGTH

    disabled = await async_client.put(
        ENDPOINT, json={"enabled": False}, headers=clerk_admin_headers
    )
    assert disabled.json() == {"enabled": False, "token": token}
    again = await async_client.put(ENDPOINT, json={"enabled": True}, headers=clerk_admin_headers)
    assert again.json() == {"enabled": True, "token": token}


async def test_regenerating_the_link_replaces_the_token(
    async_client, db_session, clerk_admin_headers
):
    await _org_settings(db_session)
    first = (
        await async_client.put(ENDPOINT, json={"enabled": True}, headers=clerk_admin_headers)
    ).json()["token"]

    regenerated = await async_client.post(REGENERATE, headers=clerk_admin_headers)

    assert regenerated.status_code == 200
    second = regenerated.json()["token"]
    assert regenerated.json()["enabled"] is True
    assert len(second) == TOKEN_LENGTH
    assert second != first


async def test_public_timetable_switch_is_not_scheduler_state(
    async_client, db_session, clerk_admin_headers
):
    await _org_settings(db_session)
    before = await _state_events(db_session)

    responses = [
        await async_client.put(ENDPOINT, json={"enabled": True}, headers=clerk_admin_headers),
        await async_client.post(REGENERATE, headers=clerk_admin_headers),
        await async_client.put(ENDPOINT, json={"enabled": False}, headers=clerk_admin_headers),
    ]

    assert [response.status_code for response in responses] == [200, 200, 200]
    assert await _state_events(db_session) == before


async def test_public_timetable_settings_are_admin_only_and_strict(
    async_client, db_session, clerk_admin_headers, clerk_teacher_headers
):
    await _org_settings(db_session)

    assert (await async_client.get(ENDPOINT)).status_code == 401
    teacher_write = await async_client.put(
        ENDPOINT, json={"enabled": True}, headers=clerk_teacher_headers
    )
    assert teacher_write.status_code == 403
    assert (await async_client.post(REGENERATE, headers=clerk_teacher_headers)).status_code == 403
    invalid = await async_client.put(
        ENDPOINT, json={"enabled": "yes"}, headers=clerk_admin_headers
    )
    assert invalid.status_code == 422

    unchanged = await async_client.get(ENDPOINT, headers=clerk_admin_headers)
    assert unchanged.json() == {"enabled": False, "token": None}
