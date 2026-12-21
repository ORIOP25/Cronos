"""Phase 3 S13: merge room types (W02).

Covers F3-R23 (move a room type's active rooms and subjects into another type,
clear the preflight blocker and stale pending proposals) and F3-R24 (Normal is
fixed as source), plus tenant isolation, same-type validation and archived
history preservation.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select

from app import models
from app.config import settings
from app.scheduler.infrastructure.models import SchedulerJobV1, SchedulerProposalV1
from app.services.preflight_service import PreflightService
from tests._support.db_fixtures import (
    MOCK_ORG_ID,
    create_org_and_user,
    get_school_room_type_id,
)
from tests._support.scheduler_v1 import seed_generatable_school

API = settings.API_V1_STR


async def _organization_id(db_session, clerk_org_id: str) -> int:
    return await db_session.scalar(
        select(models.Organization.id).where(models.Organization.clerk_org_id == clerk_org_id)
    )


async def _type_id(db_session, organization_id: int, name: str) -> int:
    return await get_school_room_type_id(db_session, organization_id, name)


async def _active_type_names(async_client, headers: dict) -> set[str]:
    resp = await async_client.get(f"{API}/room-types/", headers=headers)
    assert resp.status_code == 200
    return {item["name"] for item in resp.json()}


async def test_f3_r23_merge_moves_rooms_and_subjects_clears_preflight_and_stales_proposal(
    async_client, db_session
):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="s13_r23_admin",
        clerk_org_id="s13_r23_org",
    )
    organization_id = seed.organization.id
    school_year_id = seed.year.id
    normal_id = await _type_id(db_session, organization_id, "Normal")
    sala = models.SchoolRoomType(organization_id=organization_id, name="Sala", is_normal=False)
    db_session.add(sala)
    await db_session.flush()
    seed.room.room_type_id = sala.id
    moved_subjects = [
        models.Subject(name="Prática 1", organization_id=organization_id, room_type_id=sala.id),
        models.Subject(name="Prática 2", organization_id=organization_id, room_type_id=sala.id),
    ]
    db_session.add_all(
        [
            models.Room(
                name="Sala 2",
                capacity=25,
                organization_id=organization_id,
                room_type_id=sala.id,
            ),
            models.Room(
                name="Sala 3",
                capacity=25,
                organization_id=organization_id,
                room_type_id=sala.id,
            ),
            *moved_subjects,
        ]
    )
    await db_session.flush()
    moved_subject_ids = [subject.id for subject in moved_subjects]
    sala_id = sala.id
    now = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)
    job = SchedulerJobV1(
        organization_id=organization_id,
        school_year_id=seed.year.id,
        strategy="COMPLETE_GENERATION",
        status="SUCCEEDED",
        origin="s13-test",
        revision=1,
        attempt_token=1,
        requested_by_membership_id=seed.membership.id,
        input_revision_used=seed.state.input_revision,
        planning_revision_used=seed.state.planning_revision,
        snapshot_digest="a" * 64,
        queued_at=now,
        finished_at=now,
        result_code="COMPLETE_SUCCESS",
    )
    db_session.add(job)
    await db_session.flush()
    db_session.add(
        SchedulerProposalV1(
            organization_id=organization_id,
            school_year_id=seed.year.id,
            job_id=job.id,
            status="PENDING",
            snapshot_digest="a" * 64,
            policy_version="baseline-v1",
            input_revision_used=seed.state.input_revision,
            planning_revision_used=seed.state.planning_revision,
            created_at=now,
        )
    )
    await db_session.commit()

    before_report = await PreflightService(db_session).evaluate(
        organization_id=organization_id,
        school_year_id=school_year_id,
        resolve_fingerprint=False,
    )
    room_issues = [issue for issue in before_report.issues if issue.code == "NO_ELIGIBLE_ROOM"]
    assert room_issues
    assert "«Normal»" in room_issues[0].message
    assert "Mover salas e disciplinas para…" in room_issues[0].message
    assert "Configuração da escola" in room_issues[0].message

    headers = {"Authorization": "Bearer s13_r23_admin"}
    draft_before = await async_client.get("/api/v1/scheduler/drafts/current", headers=headers)
    assert draft_before.status_code == 200
    assert draft_before.json()["is_stale"] is False

    resp = await async_client.post(
        f"{API}/room-types/{sala_id}/merge",
        json={"target_id": normal_id},
        headers=headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["target"]["id"] == normal_id
    assert body["target"]["room_count"] == 3
    assert body["moved_rooms"] == 3
    assert body["moved_subjects"] == 2
    assert body["remove_effect"] == "hard_delete"

    db_session.expire_all()
    moved_room_ids = list(
        await db_session.scalars(
            select(models.Room.id).where(
                models.Room.organization_id == organization_id,
                models.Room.name.in_(["Sala", "Sala 2", "Sala 3"]),
            )
        )
    )
    assert len(moved_room_ids) == 3
    assert set(
        await db_session.scalars(
            select(models.Room.room_type_id).where(
                models.Room.organization_id == organization_id,
                models.Room.id.in_(moved_room_ids),
            )
        )
    ) == {normal_id}
    assert set(
        await db_session.scalars(
            select(models.Subject.room_type_id).where(
                models.Subject.organization_id == organization_id,
                models.Subject.id.in_(moved_subject_ids),
            )
        )
    ) == {normal_id}
    assert (
        await db_session.scalar(
            select(models.SchoolRoomType.id).where(models.SchoolRoomType.id == sala_id)
        )
        is None
    )
    assert "Sala" not in await _active_type_names(async_client, headers)

    after_report = await PreflightService(db_session).evaluate(
        organization_id=organization_id,
        school_year_id=school_year_id,
        resolve_fingerprint=False,
    )
    assert "NO_ELIGIBLE_ROOM" not in {issue.code for issue in after_report.issues}

    await db_session.refresh(seed.state)
    assert seed.state.scheduler_state_version == 1
    draft_after = await async_client.get("/api/v1/scheduler/drafts/current", headers=headers)
    assert draft_after.status_code == 200
    assert draft_after.json()["is_stale"] is True
    assert draft_after.json()["can_approve"] is False


async def test_f3_r24_normal_as_source_is_rejected_and_nothing_changes(
    async_client, db_session, clerk_admin_headers: dict
):
    organization_id = await _organization_id(db_session, MOCK_ORG_ID)
    normal_id = await _type_id(db_session, organization_id, "Normal")
    target_id = await _type_id(db_session, organization_id, "Ginásio")
    room = models.Room(
        name="Sala Normal",
        organization_id=organization_id,
        room_type_id=normal_id,
    )
    subject = models.Subject(
        name="Disciplina Normal",
        organization_id=organization_id,
        room_type_id=normal_id,
    )
    db_session.add_all([room, subject])
    await db_session.commit()

    resp = await async_client.post(
        f"{API}/room-types/{normal_id}/merge",
        json={"target_id": target_id},
        headers=clerk_admin_headers,
    )
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "room_type_fixed"

    db_session.expire_all()
    await db_session.refresh(room)
    await db_session.refresh(subject)
    assert room.room_type_id == normal_id
    assert subject.room_type_id == normal_id
    names = await _active_type_names(async_client, clerk_admin_headers)
    assert {"Normal", "Ginásio"} <= names


async def test_merge_into_the_same_type_is_rejected(
    async_client, db_session, clerk_admin_headers: dict
):
    organization_id = await _organization_id(db_session, MOCK_ORG_ID)
    target_id = await _type_id(db_session, organization_id, "Artes")
    resp = await async_client.post(
        f"{API}/room-types/{target_id}/merge",
        json={"target_id": target_id},
        headers=clerk_admin_headers,
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "room_type_merge_same"
    assert "Artes" in await _active_type_names(async_client, clerk_admin_headers)


async def test_merge_is_tenant_scoped_and_ignores_archived_types(
    async_client, db_session, clerk_admin_headers: dict
):
    await create_org_and_user(
        db_session,
        clerk_user_id="rt_merge_admin_b",
        clerk_org_id="org_rt_merge_b",
        org_name="Escola Secundária B",
    )
    await db_session.commit()
    headers_b = {"Authorization": "Bearer test_rt_merge_admin_b"}
    org_a = await _organization_id(db_session, MOCK_ORG_ID)
    org_b = await _organization_id(db_session, "org_rt_merge_b")
    type_a = await _type_id(db_session, org_a, "Artes")
    type_b = await _type_id(db_session, org_b, "Artes")
    normal_a = await _type_id(db_session, org_a, "Normal")
    room_a = models.Room(name="Sala A", organization_id=org_a, room_type_id=type_a)
    room_b = models.Room(name="Sala B", organization_id=org_b, room_type_id=type_b)
    archived_type = models.SchoolRoomType(
        organization_id=org_a, name="Arquivado", is_normal=False, is_archived=True
    )
    db_session.add_all([room_a, room_b, archived_type])
    await db_session.commit()

    cross_target = await async_client.post(
        f"{API}/room-types/{type_a}/merge",
        json={"target_id": type_b},
        headers=clerk_admin_headers,
    )
    assert cross_target.status_code == 404
    cross_source = await async_client.post(
        f"{API}/room-types/{type_b}/merge",
        json={"target_id": normal_a},
        headers=clerk_admin_headers,
    )
    assert cross_source.status_code == 404
    archived_target = await async_client.post(
        f"{API}/room-types/{type_a}/merge",
        json={"target_id": archived_type.id},
        headers=clerk_admin_headers,
    )
    assert archived_target.status_code == 404
    archived_source = await async_client.post(
        f"{API}/room-types/{archived_type.id}/merge",
        json={"target_id": normal_a},
        headers=clerk_admin_headers,
    )
    assert archived_source.status_code == 404

    db_session.expire_all()
    await db_session.refresh(room_a)
    await db_session.refresh(room_b)
    assert room_a.room_type_id == type_a
    assert room_b.room_type_id == type_b
    assert "Artes" in await _active_type_names(async_client, clerk_admin_headers)
    assert "Artes" in await _active_type_names(async_client, headers_b)


async def test_merge_archives_source_that_keeps_archived_history(
    async_client, db_session, clerk_admin_headers: dict
):
    organization_id = await _organization_id(db_session, MOCK_ORG_ID)
    normal_id = await _type_id(db_session, organization_id, "Normal")
    created = await async_client.post(
        f"{API}/room-types/", json={"name": "Oficina"}, headers=clerk_admin_headers
    )
    assert created.status_code == 201
    source_id = created.json()["id"]
    active_room = models.Room(
        name="Sala Oficina", organization_id=organization_id, room_type_id=source_id
    )
    archived_room = models.Room(
        name="Sala Oficina Antiga",
        organization_id=organization_id,
        room_type_id=source_id,
        is_archived=True,
    )
    db_session.add_all([active_room, archived_room])
    await db_session.commit()

    resp = await async_client.post(
        f"{API}/room-types/{source_id}/merge",
        json={"target_id": normal_id},
        headers=clerk_admin_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["moved_rooms"] == 1
    assert body["moved_subjects"] == 0
    assert body["remove_effect"] == "archive"

    db_session.expire_all()
    await db_session.refresh(active_room)
    await db_session.refresh(archived_room)
    assert active_room.room_type_id == normal_id
    assert archived_room.room_type_id == source_id
    source = await db_session.get(models.SchoolRoomType, source_id)
    assert source is not None and source.is_archived is True
    assert "Oficina" not in await _active_type_names(async_client, clerk_admin_headers)
