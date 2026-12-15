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
