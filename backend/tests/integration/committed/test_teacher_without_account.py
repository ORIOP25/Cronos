"""Database rules for teachers without an account and the two lesson switches (phase 1, S1)."""

from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import models

pytestmark = pytest.mark.postgresql

TEACHER_MODES = models.TeacherAccessMode


async def _organization(db_session) -> models.Organization:
    organization = models.Organization(
        name="School", clerk_org_id=f"org_{uuid4().hex}", plan_status="active"
    )
    db_session.add(organization)
    await db_session.flush()
    return organization


async def _add_membership(db_session, organization, *, account=False, **fields):
    user = None
    if account:
        user = models.User(
            name="Account", email=f"{uuid4().hex}@test.com", clerk_user_id=f"user_{uuid4().hex}"
        )
        db_session.add(user)
        await db_session.flush()
    membership = models.OrganizationMembership(
        organization_id=organization.id,
        account_id=user.id if user else None,
        organization_display_name="Member",
        **fields,
    )
    db_session.add(membership)
    await db_session.flush()
    return membership


async def _teacher(db_session, organization, process_number=None) -> models.Teacher:
    membership = await _add_membership(
        db_session, organization, can_teach=True, teacher_access_mode=TEACHER_MODES.scheduler_only
    )
    teacher = models.Teacher(
        organization_id=organization.id,
        organization_membership_id=membership.id,
        process_number=process_number,
    )
    db_session.add(teacher)
    await db_session.flush()
    return teacher


class TestMembershipWithoutAccount:
    async def test_scheduler_only_teacher_can_exist_without_an_account(self, db_session):
        organization = await _organization(db_session)

        membership = await _add_membership(
            db_session,
            organization,
            can_teach=True,
            teacher_access_mode=TEACHER_MODES.scheduler_only,
        )

        assert membership.id is not None
        assert membership.account_id is None

    async def test_admin_without_an_account_is_rejected(self, db_session):
        organization = await _organization(db_session)

        with pytest.raises(IntegrityError, match="ck_membership_account_required"):
            await _add_membership(db_session, organization, can_admin=True)
        await db_session.rollback()

    async def test_platform_teacher_without_an_account_is_rejected(self, db_session):
        organization = await _organization(db_session)

        with pytest.raises(IntegrityError, match="ck_membership_account_required"):
            await _add_membership(
                db_session,
                organization,
                can_teach=True,
                teacher_access_mode=TEACHER_MODES.platform,
            )
        await db_session.rollback()


class TestTeacherProcessNumber:
    async def test_same_number_is_accepted_in_two_schools(self, db_session):
        first = await _teacher(db_session, await _organization(db_session), "1234")
        second = await _teacher(db_session, await _organization(db_session), "1234")

        assert first.process_number == second.process_number == "1234"

    async def test_same_number_twice_in_one_school_is_rejected(self, db_session):
        organization = await _organization(db_session)
        await _teacher(db_session, organization, "1234")

        with pytest.raises(IntegrityError, match="uq_teacher_org_process_number"):
            await _teacher(db_session, organization, "1234")
        await db_session.rollback()

    async def test_leading_zeros_are_kept(self, db_session):
        teacher_id = (await _teacher(db_session, await _organization(db_session), "007")).id
        db_session.expire_all()

        stored = await db_session.scalar(
            select(models.Teacher.process_number).where(models.Teacher.id == teacher_id)
        )

        assert stored == "007"

    async def test_blank_number_is_rejected(self, db_session):
        with pytest.raises(IntegrityError, match="ck_teacher_process_number_not_blank"):
            await _teacher(db_session, await _organization(db_session), "  ")
        await db_session.rollback()

    async def test_teachers_without_a_number_do_not_collide(self, db_session):
        organization = await _organization(db_session)

        await _teacher(db_session, organization)
        await _teacher(db_session, organization)


class TestLessonSwitches:
    async def test_new_school_settings_start_with_both_switches_on(self, db_session):
        organization = await _organization(db_session)
        school_settings = models.OrganizationSettings(organization_id=organization.id)
        db_session.add(school_settings)
        await db_session.flush()
        await db_session.refresh(school_settings)

        assert school_settings.lesson_logs_enabled is True
        assert school_settings.lesson_approval_enabled is True

    async def test_logs_off_with_approval_on_is_rejected(self, db_session):
        organization = await _organization(db_session)
        db_session.add(
            models.OrganizationSettings(
                organization_id=organization.id,
                lesson_logs_enabled=False,
                lesson_approval_enabled=True,
            )
        )

        with pytest.raises(IntegrityError, match="ck_org_settings_logs_off_approval_off"):
            await db_session.flush()
        await db_session.rollback()

    async def test_logs_off_with_approval_off_is_accepted(self, db_session):
        organization = await _organization(db_session)
        db_session.add(
            models.OrganizationSettings(
                organization_id=organization.id,
                lesson_logs_enabled=False,
                lesson_approval_enabled=False,
            )
        )

        await db_session.flush()


# --- Members API: a teacher without an account (phase 1, S2a) ---


@pytest.fixture
def provider_calls(monkeypatch):
    """Record every Clerk call. Invitations succeed, everything else is an empty success."""
    import inspect

    from app.services.clerk_access_service import ClerkAccessResult, ClerkAccessService

    calls: list[str] = []

    def recorder(name):
        async def fake(self, **_kwargs):
            calls.append(name)
            if name == "create_organization_invitation":
                return ClerkAccessResult(
                    invitation_id="inv_new",
                    invitation_status="pending",
                    expires_at=1_786_526_901_149,
                )
            return ClerkAccessResult()

        return fake

    for name, member in vars(ClerkAccessService).items():
        if inspect.iscoroutinefunction(member) and not name.startswith("_"):
            monkeypatch.setattr(ClerkAccessService, name, recorder(name))
    return calls


async def _create_numbered_teacher(async_client, headers, name="Rui Sem Email", number="00123"):
    response = await async_client.post(
        "/api/v1/members",
        headers=headers,
        json={
            "organization_display_name": name,
            "process_number": number,
            "capabilities": ["teacher"],
            "teacher_access_mode": "scheduler_only",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _operations_count(db_session) -> int:
    return len((await db_session.scalars(select(models.MemberAccessOperation))).all())


class TestTeacherWithoutAccountApi:
    async def test_create_without_email_never_reaches_the_provider(
        self, async_client, clerk_admin_headers, db_session, provider_calls
    ):
        from app.services.member_reconciliation_service import run_scheduled_reconciliation

        created = await _create_numbered_teacher(async_client, clerk_admin_headers)
        await db_session.commit()
        organization_id = created["organization_id"]

        await run_scheduled_reconciliation(db_session, organization_id=organization_id)

        membership = await db_session.get(models.OrganizationMembership, created["id"])
        assert (created["email"], created["process_number"]) == (None, "00123")
        assert (created["access_status"], created["clerk_user_id"]) == ("none", None)
        assert membership.account_id is None
        assert membership.clerk_invitation_id is None
        assert await _operations_count(db_session) == 0
        assert provider_calls == []

    async def test_the_screen_payload_with_a_blank_email_creates_and_edits_the_teacher(
        self, async_client, clerk_admin_headers
    ):
        payload = {
            "organization_display_name": "Rui Do Ecrã",
            "email": "",
            "process_number": "00456",
            "capabilities": ["teacher"],
            "subject_ids": [],
            "teacher_access_mode": "scheduler_only",
        }

        created = await async_client.post(
            "/api/v1/members", headers=clerk_admin_headers, json=payload
        )
        edited = await async_client.patch(
            f"/api/v1/members/{created.json()['id']}",
            headers=clerk_admin_headers,
            json={**payload, "organization_display_name": "Rui Editado", "lock_version": 1},
        )

        assert created.status_code == 201, created.text
        assert edited.status_code == 200, edited.text
        assert (edited.json()["email"], edited.json()["organization_display_name"]) == (
            None,
            "Rui Editado",
        )

    async def test_list_read_and_teacher_list_show_the_teacher(
        self, async_client, clerk_admin_headers
    ):
        created = await _create_numbered_teacher(async_client, clerk_admin_headers)

        listed = (await async_client.get("/api/v1/members", headers=clerk_admin_headers)).json()
        read = await async_client.get(
            f"/api/v1/members/{created['id']}", headers=clerk_admin_headers
        )
        teachers = (await async_client.get("/api/v1/teachers/", headers=clerk_admin_headers)).json()

        assert [m["email"] for m in listed["items"] if m["id"] == created["id"]] == [None]
        assert read.json()["process_number"] == "00123"
        assert [
            (t["email"], t["process_number"]) for t in teachers if t["id"] == created["teacher_id"]
        ] == [(None, "00123")]

    async def test_edit_name_and_number(self, async_client, clerk_admin_headers):
        created = await _create_numbered_teacher(async_client, clerk_admin_headers)

        response = await async_client.patch(
            f"/api/v1/members/{created['id']}",
            headers=clerk_admin_headers,
            json={"organization_display_name": "Rui Novo", "process_number": "999"},
        )

        assert response.status_code == 200, response.text
        assert (
            response.json()["organization_display_name"],
            response.json()["process_number"],
        ) == (
            "Rui Novo",
            "999",
        )

    async def test_giving_access_keeps_the_teacher_and_sends_one_invitation(
        self, async_client, clerk_admin_headers, db_session, provider_calls
    ):
        created = await _create_numbered_teacher(async_client, clerk_admin_headers)
        await db_session.commit()

        response = await async_client.patch(
            f"/api/v1/members/{created['id']}",
            headers=clerk_admin_headers,
            json={
                "email": "rui@example.com",
                "teacher_access_mode": "platform",
                "lock_version": created["lock_version"],
            },
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["teacher_id"] == created["teacher_id"]
        assert body["id"] == created["id"]
        assert (body["email"], body["access_status"]) == ("rui@example.com", "pending_invite")
        assert provider_calls.count("create_organization_invitation") == 1
        assert body["process_number"] == "00123"

    async def test_giving_access_without_an_email_is_refused(
        self, async_client, clerk_admin_headers, provider_calls
    ):
        created = await _create_numbered_teacher(async_client, clerk_admin_headers)

        response = await async_client.patch(
            f"/api/v1/members/{created['id']}",
            headers=clerk_admin_headers,
            json={"teacher_access_mode": "platform"},
        )

        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "member_email_required"
        assert "email" in response.json()["detail"]["message"]
        assert provider_calls == []

    async def test_adding_an_email_without_access_links_the_account_and_sends_nothing(
        self, async_client, clerk_admin_headers, db_session, provider_calls
    ):
        created = await _create_numbered_teacher(async_client, clerk_admin_headers)
        await db_session.commit()

        response = await async_client.patch(
            f"/api/v1/members/{created['id']}",
            headers=clerk_admin_headers,
            json={"email": "Rui@Example.com"},
        )

        assert response.status_code == 200, response.text
        assert (response.json()["email"], response.json()["access_status"]) == (
            "rui@example.com",
            "none",
        )
        assert response.json()["account_id"] is not None
        assert provider_calls == []
        assert await _operations_count(db_session) == 0

    async def test_email_of_another_member_is_a_conflict(self, async_client, clerk_admin_headers):
        created = await _create_numbered_teacher(async_client, clerk_admin_headers)

        response = await async_client.patch(
            f"/api/v1/members/{created['id']}",
            headers=clerk_admin_headers,
            json={"email": "admin@test.com", "teacher_access_mode": "platform"},
        )

        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "member_already_exists"

    async def test_duplicate_number_is_refused_on_create_and_update(
        self, async_client, clerk_admin_headers
    ):
        first = await _create_numbered_teacher(async_client, clerk_admin_headers, "Um", "55")
        second = await _create_numbered_teacher(async_client, clerk_admin_headers, "Dois", "56")

        duplicate_create = await async_client.post(
            "/api/v1/members",
            headers=clerk_admin_headers,
            json={
                "organization_display_name": "Tres",
                "process_number": "55",
                "capabilities": ["teacher"],
                "teacher_access_mode": "scheduler_only",
            },
        )
        duplicate_update = await async_client.patch(
            f"/api/v1/members/{second['id']}",
            headers=clerk_admin_headers,
            json={"process_number": "55"},
        )

        for response in (duplicate_create, duplicate_update):
            assert response.status_code == 409, response.text
            assert response.json()["detail"]["code"] == "process_number_in_use"
            assert "processo" in response.json()["detail"]["message"]
        assert first["process_number"] == "55"

    async def test_number_cannot_be_removed_while_there_is_no_email(
        self, async_client, clerk_admin_headers
    ):
        created = await _create_numbered_teacher(async_client, clerk_admin_headers)

        response = await async_client.patch(
            f"/api/v1/members/{created['id']}",
            headers=clerk_admin_headers,
            json={"process_number": None},
        )

        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "process_number_required"

    async def test_remove_without_history_deletes_the_member(
        self, async_client, clerk_admin_headers, provider_calls
    ):
        created = await _create_numbered_teacher(async_client, clerk_admin_headers)

        response = await async_client.post(
            f"/api/v1/members/{created['id']}/remove", headers=clerk_admin_headers
        )

        assert response.status_code == 200, response.text
        assert response.json()["remove_effect"] == "hard_delete"
        assert provider_calls == []

    async def test_archive_and_restore_with_history(
        self, async_client, clerk_admin_headers, db_session, provider_calls
    ):
        from datetime import time

        created = await _create_numbered_teacher(async_client, clerk_admin_headers)
        db_session.add(
            models.Timeslot(
                organization_id=created["organization_id"],
                day_of_week=1,
                start_time=time(9, 0),
                end_time=time(10, 0),
            )
        )
        await db_session.flush()
        slot = await db_session.scalar(
            select(models.Timeslot).where(
                models.Timeslot.organization_id == created["organization_id"]
            )
        )
        db_session.add(
            models.Availability(
                organization_id=created["organization_id"],
                teacher_id=created["teacher_id"],
                timeslot_id=slot.id,
                score=2,
            )
        )
        await db_session.commit()

        removed = await async_client.post(
            f"/api/v1/members/{created['id']}/remove", headers=clerk_admin_headers
        )
        listed = (
            await async_client.get(
                "/api/v1/members?include_archived=true", headers=clerk_admin_headers
            )
        ).json()
        restored = await async_client.post(
            f"/api/v1/members/{created['id']}/restore", headers=clerk_admin_headers
        )

        assert removed.json()["remove_effect"] == "archive"
        assert [m["lifecycle_status"] for m in listed["items"] if m["id"] == created["id"]] == [
            "archived"
        ]
        assert restored.status_code == 200, restored.text
        assert restored.json()["lifecycle_status"] == "active"
        assert provider_calls == []

    async def test_a_school_cannot_change_the_email_of_a_person_who_signs_in(
        self, async_client, clerk_admin_headers, db_session
    ):
        from tests._support.db_fixtures import create_org_and_user

        _, school_a_admin = await create_org_and_user(
            db_session,
            clerk_user_id="user_admin_school_a",
            email="admin@school-a.com",
            role="admin",
            clerk_org_id="org_school_a",
        )
        await db_session.commit()
        teacher = await _create_numbered_teacher(async_client, clerk_admin_headers)
        linked = await async_client.patch(
            f"/api/v1/members/{teacher['id']}",
            headers=clerk_admin_headers,
            json={"email": "admin@school-a.com", "lock_version": teacher["lock_version"]},
        )
        assert linked.status_code == 200, linked.text

        changed = await async_client.patch(
            f"/api/v1/members/{teacher['id']}",
            headers=clerk_admin_headers,
            json={"email": "other@school-b.com", "lock_version": linked.json()["lock_version"]},
        )

        assert changed.status_code == 409, changed.text
        assert changed.json()["detail"]["code"] == "active_identity_email_locked"
        await db_session.refresh(school_a_admin)
        assert school_a_admin.email == "admin@school-a.com"

    async def test_two_schools_never_share_a_process_number(
        self, async_client, clerk_admin_headers, db_session
    ):
        from tests._support.db_fixtures import create_org_and_user

        await create_org_and_user(
            db_session,
            clerk_user_id="user_admin_other",
            email="admin@other-school.com",
            role="admin",
            clerk_org_id="org_other_school",
        )
        await db_session.commit()
        other_headers = {"Authorization": "Bearer test_user_admin_other"}

        mine = await _create_numbered_teacher(async_client, clerk_admin_headers, "Minha", "777")
        theirs = await _create_numbered_teacher(async_client, other_headers, "Deles", "777")
        mine_list = (await async_client.get("/api/v1/members", headers=clerk_admin_headers)).json()
        theirs_list = (await async_client.get("/api/v1/members", headers=other_headers)).json()
        cross_read = await async_client.get(
            f"/api/v1/members/{theirs['id']}", headers=clerk_admin_headers
        )
        cross_update = await async_client.patch(
            f"/api/v1/members/{theirs['id']}",
            headers=clerk_admin_headers,
            json={"process_number": "1"},
        )

        assert mine["teacher_id"] != theirs["teacher_id"]
        assert [
            m["organization_display_name"]
            for m in mine_list["items"]
            if m["process_number"] == "777"
        ] == ["Minha"]
        assert [
            m["organization_display_name"]
            for m in theirs_list["items"]
            if m["process_number"] == "777"
        ] == ["Deles"]
        assert cross_read.status_code == 404
        assert cross_update.status_code == 404
