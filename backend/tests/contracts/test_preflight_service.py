from datetime import UTC, date, datetime, time, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import insert, select

from app import models, schemas
from app.api import deps
from app.main import app
from app.scheduler.domain.candidate import SchedulingStrategy
from app.scheduler.infrastructure.snapshot import SnapshotConfigurationError, load_snapshot
from app.services.preflight_service import (
    PreflightService,
    _validate_room_requirements,
    _validate_subject_requirements,
)
from app.services.progression_service import get_progression
from app.services.room_type_service import ensure_initial_room_types
from tests._support.db_fixtures import (
    accept_current_legal_documents,
    create_org_and_user,
    create_teacher_profile,
    get_school_room_type_id,
)
from tests._support.scheduler_v1 import MOMENT, seed_generatable_school

pytestmark = pytest.mark.postgresql


async def _create_org_and_admin(db_session, org_name: str, clerk_org: str):
    org = models.Organization(
        name=org_name,
        clerk_org_id=clerk_org,
        plan_status=models.OrganizationPlanStatus.active,
        foundation_status=models.OrganizationFoundationStatus.COMPLETED,
        foundation_completed_at=datetime.now(UTC),
    )
    db_session.add(org)
    await db_session.flush()
    await ensure_initial_room_types(db_session, org.id)

    user = models.User(
        name="Preflight Admin",
        email=f"preflight_{clerk_org}@test.com",
        clerk_user_id=f"user_{clerk_org}",
    )
    db_session.add(user)
    await db_session.flush()

    mem = models.OrganizationMembership(
        organization_id=org.id,
        account_id=user.id,
        organization_display_name="Preflight Admin",
        lifecycle_status=models.MembershipLifecycleStatus.active,
        access_status=models.MembershipAccessStatus.active,
        clerk_membership_id=f"mem_{clerk_org}",
        can_admin=True,
        can_teach=False,
    )
    db_session.add(mem)
    await db_session.flush()
    await accept_current_legal_documents(
        db_session,
        organization_id=org.id,
        membership_id=mem.id,
    )
    return org, user, mem


@pytest.fixture
def override_auth_actor(db_session):
    async def _get_db():
        yield db_session

    app.dependency_overrides[deps.get_db] = _get_db

    def _override(actor: deps.Actor):
        async def _get_current_user_override():
            return actor

        app.dependency_overrides[deps.get_current_user] = _get_current_user_override

    yield _override
    app.dependency_overrides.pop(deps.get_current_user, None)
    app.dependency_overrides.pop(deps.get_db, None)


def _blockers(report) -> list[str]:
    return [issue.code for issue in report.issues if issue.severity == "BLOCKER"]


async def test_preflight_service_returns_canonical_report(db_session):
    org, user, mem = await _create_org_and_admin(
        db_session, "Preflight Service School", "org_preflight_svc"
    )

    # Add academic year settings
    settings = models.OrganizationSettings(
        organization_id=org.id,
        school_start_date=date(2025, 9, 15),
        school_hard_end_date=date(2026, 7, 31),
    )
    db_session.add(settings)

    # Add timeslot
    ts = models.Timeslot(
        organization_id=org.id,
        day_of_week=0,
        start_time=time(8, 30),
        end_time=time(9, 20),
    )
    db_session.add(ts)
    await db_session.flush()

    service = PreflightService(db_session)
    report = await service.evaluate(organization_id=org.id)

    assert report.status == "BLOCKED"
    issue_codes = {issue.code for issue in report.issues}
    assert "ACTIVE_SCHOOL_YEAR_REQUIRED" in issue_codes
    assert "MISSING_ROOMS" in issue_codes
    assert "MISSING_TEACHERS" in issue_codes


async def _create_repair_org(db_session, org_name: str, clerk_org: str, *, window_days: int):
    org, _user, _mem = await _create_org_and_admin(db_session, org_name, clerk_org)
    today = date.today()
    db_session.add_all(
        [
            models.OrganizationSettings(
                organization_id=org.id,
                school_start_date=today - timedelta(days=30),
                school_hard_end_date=today + timedelta(days=60),
                repair_stability_window_days=window_days,
            ),
            models.SchedulerSchoolYear(
                organization_id=org.id,
                label="2025/2026",
                start_date=today - timedelta(days=30),
                hard_end_date=today + timedelta(days=60),
                timezone="Europe/Lisbon",
            ),
        ]
    )
    await db_session.flush()
    return org


async def test_preflight_repair_without_timeslots_keeps_missing_timeslots(db_session):
    org = await _create_repair_org(
        db_session, "Repair No Grid School", "org_repair_no_grid", window_days=14
    )

    report = await PreflightService(db_session).evaluate(
        organization_id=org.id,
        strategy=models.ScheduleGenerationStrategy.ADAPTIVE_REPAIR,
        resolve_fingerprint=False,
    )

    issue_codes = {issue.code for issue in report.issues}
    assert "MISSING_TIMESLOTS" in issue_codes
    assert "REPAIR_WINDOW_INFEASIBLE" not in issue_codes


async def test_preflight_repair_window_counts_grid_days(db_session):
    org = await _create_repair_org(
        db_session, "Repair Grid School", "org_repair_grid", window_days=5
    )
    school_year = await db_session.scalar(
        select(models.SchedulerSchoolYear).where(
            models.SchedulerSchoolYear.organization_id == org.id
        )
    )
    db_session.add(
        models.Timeslot(
            organization_id=org.id,
            day_of_week=0,
            start_time=time(9, 0),
            end_time=time(10, 0),
        )
    )
    await db_session.flush()
    school_year.hard_end_date = date.today() + timedelta(days=7)
    settings = await db_session.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == org.id
        )
    )
    settings.school_hard_end_date = school_year.hard_end_date
    await db_session.flush()

    blocked = await PreflightService(db_session).evaluate(
        organization_id=org.id,
        school_year_id=school_year.id,
        strategy=models.ScheduleGenerationStrategy.ADAPTIVE_REPAIR,
        resolve_fingerprint=False,
    )
    assert "REPAIR_WINDOW_INFEASIBLE" in {issue.code for issue in blocked.issues}

    school_year.hard_end_date = date.today() + timedelta(days=60)
    settings.school_hard_end_date = school_year.hard_end_date
    await db_session.flush()

    allowed = await PreflightService(db_session).evaluate(
        organization_id=org.id,
        school_year_id=school_year.id,
        strategy=models.ScheduleGenerationStrategy.ADAPTIVE_REPAIR,
        resolve_fingerprint=False,
    )
    assert "REPAIR_WINDOW_INFEASIBLE" not in {issue.code for issue in allowed.issues}


async def test_preflight_endpoint_returns_report(db_session, override_auth_actor):
    org, user, mem = await _create_org_and_admin(
        db_session, "Preflight API School", "org_preflight_api"
    )
    actor = deps.Actor(
        account_id=user.id,
        clerk_user_id=user.clerk_user_id,
        organization_id=org.id,
        membership_id=mem.id,
        can_admin=True,
        can_teach=False,
        teacher_id=None,
    )
    override_auth_actor(actor)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get("/api/v1/readiness/prevalidation")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "BLOCKED"
        assert "issues" in data
        assert any(issue["code"] == "ACTIVE_SCHOOL_YEAR_REQUIRED" for issue in data["issues"])


async def test_preflight_rejects_room_that_cannot_fit_assigned_class(db_session):
    org, _ = await create_org_and_user(
        db_session,
        clerk_user_id="preflight-room-user",
        clerk_org_id="preflight-room-org",
    )
    laboratory_type = await db_session.scalar(
        select(models.SchoolRoomType).where(
            models.SchoolRoomType.organization_id == org.id,
            models.SchoolRoomType.name == "Laboratório",
        )
    )
    oficina_type = models.SchoolRoomType(
        organization_id=org.id,
        name="Oficina",
        is_normal=False,
    )
    db_session.add(oficina_type)
    await db_session.flush()
    course = models.Course(organization_id=org.id, name="Curso", abbreviation="C")
    subject = models.Subject(
        organization_id=org.id,
        name="Laboratório",
        room_type_id=laboratory_type.id,
    )
    db_session.add_all([course, subject])
    await db_session.flush()
    school_class = models.Class(
        organization_id=org.id,
        course_id=course.id,
        name="Turma grande",
        size=30,
        grade_level=10,
        start_year=2025,
        end_year=2028,
    )
    db_session.add(school_class)
    await db_session.flush()
    db_session.add(
        models.Module(
            organization_id=org.id,
            subject_id=subject.id,
            name="Módulo",
            required_minutes=60,
            order=0,
        )
    )
    teacher = await create_teacher_profile(
        db_session, organization_id=org.id, subject_ids=[subject.id]
    )
    db_session.add(
        models.ClassSubjectLink(
            organization_id=org.id,
            class_id=school_class.id,
            subject_id=subject.id,
            grade_level=10,
            teacher_id=teacher.id,
        )
    )
    db_session.add(
        models.Room(
            organization_id=org.id,
            name="Lab pequeno",
            capacity=20,
            room_type_id=laboratory_type.id,
        )
    )
    await db_session.flush()

    issues = await _validate_room_requirements(db_session, org.id)

    assert issues and issues[0].code == "NO_ELIGIBLE_ROOM"
    assert issues[0].severity == "BLOCKER"
    assert issues[0].route == "/rooms"
    assert issues[0].context == {
        "class_id": school_class.id,
        "class_name": "Turma grande",
        "subject_id": subject.id,
        "subject_name": "Laboratório",
        "required_room_type_name": "Laboratório",
        "required_capacity": 30,
        "max_available_capacity": 20,
        "reason": "INSUFFICIENT_CAPACITY",
    }
    assert "30 alunos" in issues[0].message
    assert "20 lugares" in issues[0].message

    subject.room_type_id = oficina_type.id
    await db_session.flush()
    mismatched_type_issues = await _validate_room_requirements(db_session, org.id)
    assert mismatched_type_issues[0].context == {
        "class_id": school_class.id,
        "class_name": "Turma grande",
        "subject_id": subject.id,
        "subject_name": "Laboratório",
        "required_room_type_name": "Oficina",
        "required_capacity": 30,
        "max_available_capacity": None,
        "reason": "NO_ROOM_OF_TYPE",
    }
    assert "Oficina" in mismatched_type_issues[0].message

    assert await _validate_subject_requirements(db_session, org.id, {subject.id}) == []


async def test_preflight_ignores_archived_room(db_session):
    org, _ = await create_org_and_user(
        db_session,
        clerk_user_id="preflight-archived-room-user",
        clerk_org_id="preflight-archived-room-org",
    )
    course = models.Course(organization_id=org.id, name="Curso Sala", abbreviation="CSA")
    laboratory_type_id = await get_school_room_type_id(db_session, org.id, "Laboratório")
    subject = models.Subject(
        organization_id=org.id,
        name="Laboratório Arquivado",
        room_type_id=laboratory_type_id,
    )
    db_session.add_all([course, subject])
    await db_session.flush()
    school_class = models.Class(
        organization_id=org.id,
        course_id=course.id,
        name="Turma média",
        size=20,
        grade_level=10,
        start_year=2025,
        end_year=2028,
    )
    room = models.Room(
        organization_id=org.id,
        name="Lab arquivado",
        capacity=30,
        is_archived=True,
        room_type_id=laboratory_type_id,
    )
    db_session.add_all([school_class, room])
    await db_session.flush()
    db_session.add(
        models.Module(
            organization_id=org.id,
            subject_id=subject.id,
            name="Módulo Sala",
            required_minutes=60,
            order=0,
        )
    )
    teacher = await create_teacher_profile(
        db_session, organization_id=org.id, subject_ids=[subject.id]
    )
    db_session.add(
        models.ClassSubjectLink(
            organization_id=org.id,
            class_id=school_class.id,
            subject_id=subject.id,
            grade_level=10,
            teacher_id=teacher.id,
        )
    )
    await db_session.flush()

    blocked = await _validate_room_requirements(db_session, org.id)
    assert blocked and blocked[0].code == "NO_ELIGIBLE_ROOM"
    assert blocked[0].context["reason"] == "NO_ROOM_OF_TYPE"

    room.is_archived = False
    await db_session.flush()
    allowed = await _validate_room_requirements(db_session, org.id)
    assert allowed == []


async def _create_gym_scenario(
    db_session,
    *,
    suffix: str,
    class_name: str = "TDESP 10",
    size: int = 27,
    gym_capacities: tuple[int, ...] = (25, 26),
):
    org, _ = await create_org_and_user(
        db_session,
        clerk_user_id=f"gym-{suffix}-user",
        clerk_org_id=f"gym-{suffix}-org",
    )
    course = models.Course(organization_id=org.id, name=f"Curso {suffix}", abbreviation="TDESP")
    subject = models.Subject(
        organization_id=org.id,
        name="Treino Desportivo",
        room_type_id=await get_school_room_type_id(db_session, org.id, "Ginásio"),
    )
    db_session.add_all([course, subject])
    await db_session.flush()
    school_class = models.Class(
        organization_id=org.id,
        course_id=course.id,
        name=class_name,
        size=size,
        grade_level=10,
        start_year=2025,
        end_year=2028,
    )
    db_session.add(school_class)
    await db_session.flush()
    db_session.add(
        models.Module(
            organization_id=org.id,
            subject_id=subject.id,
            name="M1",
            required_minutes=60,
            order=0,
        )
    )
    teacher = await create_teacher_profile(
        db_session, organization_id=org.id, subject_ids=[subject.id]
    )
    db_session.add(
        models.ClassSubjectLink(
            organization_id=org.id,
            class_id=school_class.id,
            subject_id=subject.id,
            grade_level=10,
            teacher_id=teacher.id,
        )
    )
    rooms = []
    for index, capacity in enumerate(gym_capacities):
        room = models.Room(
            organization_id=org.id,
            name=f"G-{index + 1:02d}",
            capacity=capacity,
            room_type_id=await get_school_room_type_id(db_session, org.id, "Ginásio"),
        )
        db_session.add(room)
        rooms.append(room)
    await db_session.flush()
    return org, school_class, subject, rooms


async def test_preflight_reports_the_exact_room_shortage(db_session):
    org, school_class, subject, rooms = await _create_gym_scenario(db_session, suffix="shortage")

    issues = await _validate_room_requirements(db_session, org.id)

    assert len(issues) == 1
    issue = issues[0]
    assert issue.code == "NO_ELIGIBLE_ROOM"
    assert issue.severity == "BLOCKER"
    assert issue.route == "/rooms"
    assert issue.context == {
        "class_id": school_class.id,
        "class_name": "TDESP 10",
        "subject_id": subject.id,
        "subject_name": "Treino Desportivo",
        "required_room_type_name": "Ginásio",
        "required_capacity": 27,
        "max_available_capacity": 26,
        "reason": "INSUFFICIENT_CAPACITY",
    }

    # Raising the largest room unblocks generation without a restart.
    rooms[1].capacity = 27
    await db_session.flush()

    assert await _validate_room_requirements(db_session, org.id) == []


async def test_preflight_room_issues_are_sorted_and_tenant_scoped(db_session):
    blocked_org, _class, _subject, _rooms = await _create_gym_scenario(db_session, suffix="blocked")
    other_org, _healthy_class, _healthy_subject, _healthy_rooms = await _create_gym_scenario(
        db_session,
        suffix="healthy",
        gym_capacities=(40,),
    )

    issues = await _validate_room_requirements(db_session, blocked_org.id)
    assert len(issues) == 1
    assert issues[0].context["class_name"] == "TDESP 10"

    # A different organization with a compatible room reports nothing.
    assert await _validate_room_requirements(db_session, other_org.id) == []


async def test_load_snapshot_carries_public_room_context(db_session):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id="room-snapshot-user",
        clerk_org_id="room-snapshot-org",
    )
    seed.room.capacity = 10
    await db_session.flush()

    with pytest.raises(SnapshotConfigurationError) as error:
        await load_snapshot(
            db_session,
            seed.organization.id,
            strategy=SchedulingStrategy.COMPLETE_GENERATION,
            now_utc=MOMENT,
            school_year_id=seed.year.id,
        )

    assert error.value.code == "NO_ELIGIBLE_ROOM"
    assert error.value.public_context["room_issues"] == [
        {
            "class_id": seed.class_.id,
            "class_name": "A",
            "subject_id": seed.subject.id,
            "subject_name": "Subject",
            "required_room_type_name": "Normal",
            "required_capacity": 20,
            "max_available_capacity": 10,
            "reason": "INSUFFICIENT_CAPACITY",
        }
    ]


async def test_preparation_dashboard_embeds_single_prevalidation_snapshot(
    db_session, override_auth_actor
):
    org, user, mem = await _create_org_and_admin(
        db_session, "Dashboard Preflight School", "org_dashboard_preflight"
    )
    override_auth_actor(
        deps.Actor(
            account_id=user.id,
            clerk_user_id=user.clerk_user_id,
            organization_id=org.id,
            membership_id=mem.id,
            can_admin=True,
            can_teach=False,
            teacher_id=None,
        )
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        response = await ac.get("/api/v1/dashboard")

    assert response.status_code == 200
    payload = response.json()
    assert payload["mode"] == "PREPARATION"
    assert payload["bases"]["fingerprint"] is None
    assert payload["prevalidation"]["fingerprint"] is None


async def test_preflight_blocks_invalid_teacher_assignment_archived_or_unqualified(db_session):
    org, user, mem = await _create_org_and_admin(
        db_session, "Teacher Preflight School", "org_teacher_preflight"
    )

    school_year = models.SchedulerSchoolYear(
        organization_id=org.id,
        label="2025/2026",
        start_date=date(2025, 9, 1),
        hard_end_date=date(2026, 6, 30),
        is_active=True,
    )
    settings = models.OrganizationSettings(
        organization_id=org.id,
        school_start_date=date(2025, 9, 1),
        school_hard_end_date=date(2026, 6, 30),
    )
    timeslot = models.Timeslot(
        organization_id=org.id,
        day_of_week=0,
        start_time=time(8, 30),
        end_time=time(9, 20),
    )
    course = models.Course(
        organization_id=org.id,
        name="Curso Informática",
        abbreviation="TGPSI",
    )
    subject = models.Subject(
        organization_id=org.id,
        name="Programação",
        room_type_id=await get_school_room_type_id(db_session, org.id, "Normal"),
    )
    subject_without_teacher = models.Subject(
        organization_id=org.id,
        name="Redes",
        room_type_id=await get_school_room_type_id(db_session, org.id, "Normal"),
    )
    room = models.Room(
        organization_id=org.id,
        name="Sala A",
        capacity=30,
        room_type_id=await get_school_room_type_id(db_session, org.id, "Normal"),
    )
    db_session.add_all(
        [school_year, settings, timeslot, course, subject, subject_without_teacher, room]
    )
    await db_session.flush()

    school_year_state = models.SchedulerSchoolYearState(
        organization_id=org.id,
        school_year_id=school_year.id,
        school_year_publication_state=models.SchoolYearPublicationState.UNPUBLISHED,
        scheduler_state_version=1,
    )
    school_class = models.Class(
        organization_id=org.id,
        course_id=course.id,
        name="10º TGPSI",
        size=20,
        grade_level=10,
        start_year=2025,
        end_year=2028,
    )
    module = models.Module(
        organization_id=org.id,
        subject_id=subject.id,
        name="M1",
        required_minutes=60,
        order=0,
    )
    class_without_teacher = models.Class(
        organization_id=org.id,
        course_id=course.id,
        name="10º Redes",
        size=20,
        grade_level=10,
        start_year=2025,
        end_year=2028,
    )
    module_without_teacher = models.Module(
        organization_id=org.id,
        subject_id=subject_without_teacher.id,
        name="R1",
        required_minutes=60,
        order=0,
    )
    db_session.add_all(
        [school_year_state, school_class, module, class_without_teacher, module_without_teacher]
    )
    await db_session.flush()

    teacher = await create_teacher_profile(
        db_session,
        organization_id=org.id,
        name="Prof. Elegível",
        subject_ids=[subject.id],
    )
    link = models.ClassSubjectLink(
        organization_id=org.id,
        class_id=school_class.id,
        subject_id=subject.id,
        grade_level=10,
        teacher_id=teacher.id,
    )
    missing_teacher_link = models.ClassSubjectLink(
        organization_id=org.id,
        class_id=class_without_teacher.id,
        subject_id=subject_without_teacher.id,
        grade_level=10,
        teacher_id=None,
    )
    avail = models.Availability(
        organization_id=org.id,
        teacher_id=teacher.id,
        timeslot_id=timeslot.id,
        score=2,
    )
    teacher.availability_submitted = True
    db_session.add_all([link, missing_teacher_link, avail])
    await db_session.flush()
    # Both links start with their module selected so only the teacher rules
    # are under test (the selection is separate evidence).
    await db_session.execute(
        models.class_subject_module.insert(),
        [
            {
                "organization_id": org.id,
                "class_subject_link_id": link.id,
                "module_id": module.id,
            },
            {
                "organization_id": org.id,
                "class_subject_link_id": missing_teacher_link.id,
                "module_id": module_without_teacher.id,
            },
        ],
    )
    await db_session.flush()

    # Step 1: A missing teacher warns even when another assignment is valid.
    from sqlalchemy import delete, insert

    service = PreflightService(db_session)
    report = await service.evaluate(organization_id=org.id, school_year_id=school_year.id)
    assert _blockers(report) == []
    assert report.status == "READY_WITH_WARNINGS"
    missing_teacher_issue = next(
        (i for i in report.issues if i.code == "INVALID_TEACHER_ASSIGNMENT"), None
    )
    assert missing_teacher_issue is not None
    assert missing_teacher_issue.severity == "WARNING"
    assert "não tem professor atribuído" in missing_teacher_issue.message
    assert missing_teacher_issue.route == (
        f"/courses/{course.id}/classes/{class_without_teacher.id}/subjects"
    )

    # Assign an eligible teacher: the same setup is READY again.
    missing_teacher_link.teacher_id = teacher.id
    await db_session.execute(
        insert(models.teacher_subject_link).values(
            organization_id=org.id,
            teacher_id=teacher.id,
            subject_id=subject_without_teacher.id,
        )
    )
    await db_session.flush()
    report = await service.evaluate(organization_id=org.id, school_year_id=school_year.id)
    assert _blockers(report) == []
    assert report.status == "READY"
    assert not any(issue.code == "INVALID_TEACHER_ASSIGNMENT" for issue in report.issues)

    # Step 2: Unqualified teacher triggers BLOCKER with link to class-subject
    await db_session.execute(
        delete(models.teacher_subject_link).where(
            models.teacher_subject_link.c.organization_id == org.id,
            models.teacher_subject_link.c.teacher_id == teacher.id,
            models.teacher_subject_link.c.subject_id == subject.id,
        )
    )
    await db_session.flush()

    report_unqualified = await service.evaluate(
        organization_id=org.id, school_year_id=school_year.id
    )
    assert report_unqualified.status == "BLOCKED"
    blocker_unqualified = next(
        (i for i in report_unqualified.issues if i.code == "INVALID_TEACHER_ASSIGNMENT"), None
    )
    assert blocker_unqualified is not None
    assert blocker_unqualified.severity == "BLOCKER"
    assert blocker_unqualified.route == f"/courses/{course.id}/classes/{school_class.id}/subjects"

    # Restore qualification
    await db_session.execute(
        insert(models.teacher_subject_link).values(
            organization_id=org.id,
            teacher_id=teacher.id,
            subject_id=subject.id,
        )
    )
    await db_session.flush()

    # Step 3: Archived teacher warns, and the missing active teacher remains the blocker.
    teacher_membership = await db_session.get(
        models.OrganizationMembership, teacher.organization_membership_id
    )
    teacher_membership.lifecycle_status = models.MembershipLifecycleStatus.archived
    await db_session.flush()

    report_archived = await service.evaluate(organization_id=org.id, school_year_id=school_year.id)
    assert report_archived.status == "BLOCKED"
    assert "MISSING_TEACHERS" in {i.code for i in report_archived.issues if i.severity == "BLOCKER"}
    warning_archived = next(
        (
            i
            for i in report_archived.issues
            if i.code == "INVALID_TEACHER_ASSIGNMENT"
            and i.route == f"/courses/{course.id}/classes/{school_class.id}/subjects"
        ),
        None,
    )
    assert warning_archived is not None
    assert warning_archived.severity == "WARNING"
    assert warning_archived.route == f"/courses/{course.id}/classes/{school_class.id}/subjects"

    # Step 4: Archived teacher is excluded from generator input snapshot
    from app.services.scheduler_fingerprint_service import SchedulerFingerprintService

    fps = SchedulerFingerprintService(db_session)
    snapshot = await fps.generation_input_snapshot(
        organization_id=org.id,
        school_year_id=school_year.id,
        strategy=models.ScheduleGenerationStrategy.COMPLETE_GENERATION,
    )
    snapshot_teacher_ids = {t["id"] for t in snapshot["teachers"]}
    assert teacher.id not in snapshot_teacher_ids

    # Step 5: Restore teacher with scheduler_only mode -> passes preflight
    teacher_membership.lifecycle_status = models.MembershipLifecycleStatus.active
    teacher_membership.teacher_access_mode = models.TeacherAccessMode.scheduler_only
    teacher_membership.can_teach = True
    await db_session.flush()

    report_restored = await service.evaluate(organization_id=org.id, school_year_id=school_year.id)
    assert _blockers(report_restored) == []
    assert report_restored.status == "READY"


async def test_teacher_archive_restore_and_qualifications_invalidate_scheduler(db_session):
    from unittest.mock import AsyncMock, MagicMock

    from app.services import member_service

    organization, user, admin_mem = await _create_org_and_admin(
        db_session, "Teacher Inval School", "org_teacher_inval"
    )
    admin_actor = deps.Actor(
        account_id=user.id,
        clerk_user_id=user.clerk_user_id,
        organization_id=organization.id,
        membership_id=admin_mem.id,
        can_admin=True,
        can_teach=False,
        teacher_id=None,
    )

    school_year = models.SchedulerSchoolYear(
        organization_id=organization.id,
        label="2025/2026",
        start_date=date(2025, 9, 1),
        hard_end_date=date(2026, 6, 30),
        is_active=True,
    )
    db_session.add(school_year)
    await db_session.flush()

    school_year_state = models.SchedulerSchoolYearState(
        organization_id=organization.id,
        school_year_id=school_year.id,
        school_year_publication_state=models.SchoolYearPublicationState.UNPUBLISHED,
        scheduler_state_version=1,
    )

    subject1 = models.Subject(
        organization_id=organization.id,
        name="Sub1",
        room_type_id=await get_school_room_type_id(db_session, organization.id, "Normal"),
    )
    subject2 = models.Subject(
        organization_id=organization.id,
        name="Sub2",
        room_type_id=await get_school_room_type_id(db_session, organization.id, "Normal"),
    )
    db_session.add_all([school_year_state, subject1, subject2])
    await db_session.flush()

    teacher_account = models.User(
        email="prof.inval@example.com",
        name="Prof. Inval",
    )
    db_session.add(teacher_account)
    await db_session.flush()
    teacher_membership = models.OrganizationMembership(
        organization_id=organization.id,
        account_id=teacher_account.id,
        organization_display_name="Prof. Inval",
        lifecycle_status=models.MembershipLifecycleStatus.active,
        access_status=models.MembershipAccessStatus.none,
        teacher_access_mode=models.TeacherAccessMode.scheduler_only,
        can_admin=False,
        can_teach=True,
    )
    db_session.add(teacher_membership)
    await db_session.flush()
    teacher = await create_teacher_profile(
        db_session,
        organization_id=organization.id,
        organization_membership_id=teacher_membership.id,
        name="Prof. Inval",
        subject_ids=[subject1.id],
    )
    teacher_membership_id = teacher_membership.id

    course = models.Course(
        organization_id=organization.id,
        name="Curso Invalidação",
        abbreviation="CI",
    )
    db_session.add(course)
    await db_session.flush()
    class_ = models.Class(
        organization_id=organization.id,
        course_id=course.id,
        name="10º CI",
        size=20,
        grade_level=10,
        start_year=2025,
        end_year=2028,
    )
    module = models.Module(
        organization_id=organization.id,
        subject_id=subject1.id,
        name="Módulo Invalidação",
        required_minutes=60,
        order=0,
    )
    db_session.add_all([class_, module])
    await db_session.flush()
    db_session.add(
        models.ClassSubjectLink(
            organization_id=organization.id,
            class_id=class_.id,
            subject_id=subject1.id,
            grade_level=10,
            teacher_id=teacher.id,
        )
    )
    await db_session.flush()

    initial_version = school_year_state.scheduler_state_version

    from app.services.member_access_operation_service import MemberAccessOperationService
    from tests._support.db_fixtures import TestingSessionLocal

    mock_clerk = MagicMock()
    mock_clerk.revoke_organization_membership = AsyncMock(return_value=MagicMock(ok=True))
    mock_clerk.get_organization_membership = AsyncMock(return_value=None)
    mock_clerk.create_organization_invitation = AsyncMock(return_value=MagicMock(ok=True))
    mock_clerk.change_membership_role = AsyncMock(return_value=MagicMock(ok=True))
    operation_service = MemberAccessOperationService(TestingSessionLocal, mock_clerk)

    # 1. Archive member -> scheduler state version bumped (pending work is stale)
    await member_service.remove_member(
        db_session,
        member_id=teacher_membership_id,
        organization_id=organization.id,
        current_admin=admin_actor,
        clerk_access=mock_clerk,
        operation_service=operation_service,
    )
    await db_session.refresh(school_year_state)
    assert school_year_state.scheduler_state_version > initial_version

    # 2. Restore member -> scheduler state version bumped again
    v2 = school_year_state.scheduler_state_version
    await member_service.restore_member(
        db_session,
        member_id=teacher_membership_id,
        restore_in=schemas.MemberRestore(
            restore_access=False,
            capabilities=["teacher"],
            teacher_access_mode="scheduler_only",
        ),
        organization_id=organization.id,
        current_admin=admin_actor,
        clerk_access=mock_clerk,
        operation_service=operation_service,
    )
    await db_session.refresh(school_year_state)
    assert school_year_state.scheduler_state_version > v2

    # 3. Update qualifications (add subject2) -> scheduler state version bumped
    v3 = school_year_state.scheduler_state_version
    await member_service.update_member(
        db_session,
        member_id=teacher_membership_id,
        member_in=schemas.MemberUpdate(
            subject_ids=[subject1.id, subject2.id],
        ),
        organization_id=organization.id,
        current_admin=admin_actor,
        clerk_access=mock_clerk,
        operation_service=operation_service,
    )
    await db_session.refresh(school_year_state)
    assert school_year_state.scheduler_state_version > v3


async def _seed_class_availability_preflight(db_session, *, suffix: str):
    org, _user, _mem = await _create_org_and_admin(
        db_session, f"Class Availability {suffix}", f"org_class_availability_{suffix}"
    )
    course = models.Course(organization_id=org.id, name=f"Curso {suffix}", abbreviation="CAV")
    subject = models.Subject(
        organization_id=org.id,
        name=f"Disciplina {suffix}",
        room_type_id=await get_school_room_type_id(db_session, org.id, "Normal"),
    )
    room = models.Room(
        organization_id=org.id,
        name=f"Sala {suffix}",
        capacity=30,
        room_type_id=await get_school_room_type_id(db_session, org.id, "Normal"),
    )
    slots = [
        models.Timeslot(
            organization_id=org.id, day_of_week=0, start_time=time(9, 0), end_time=time(9, 50)
        ),
        models.Timeslot(
            organization_id=org.id, day_of_week=1, start_time=time(9, 0), end_time=time(9, 50)
        ),
    ]
    db_session.add_all([course, subject, room, *slots])
    await db_session.flush()
    module = models.Module(
        organization_id=org.id,
        subject_id=subject.id,
        name=f"Módulo {suffix}",
        required_minutes=60,
        order=0,
    )
    db_session.add(module)
    await db_session.flush()
    school_class = models.Class(
        organization_id=org.id,
        course_id=course.id,
        name=f"Turma {suffix}",
        size=20,
        grade_level=10,
        start_year=2025,
        end_year=2028,
    )
    db_session.add(school_class)
    await db_session.flush()
    teacher = await create_teacher_profile(
        db_session, organization_id=org.id, subject_ids=[subject.id]
    )
    link = models.ClassSubjectLink(
        organization_id=org.id,
        class_id=school_class.id,
        subject_id=subject.id,
        grade_level=10,
        teacher_id=teacher.id,
    )
    db_session.add(link)
    await db_session.flush()
    await db_session.execute(
        models.class_subject_module.insert().values(
            organization_id=org.id,
            class_subject_link_id=link.id,
            module_id=module.id,
        )
    )
    await db_session.flush()
    return org, school_class, course, link, slots


async def test_preflight_blocks_class_subject_without_selected_modules(db_session):
    org, _user, _mem = await _create_org_and_admin(
        db_session, "Module Preflight School", "org_module_preflight"
    )
    school_year = models.SchedulerSchoolYear(
        organization_id=org.id,
        label="2025/2026",
        start_date=date(2025, 9, 1),
        hard_end_date=date(2026, 6, 30),
        is_active=True,
    )
    db_session.add(school_year)
    await db_session.flush()
    db_session.add(
        models.SchedulerSchoolYearState(
            organization_id=org.id,
            school_year_id=school_year.id,
            school_year_publication_state=models.SchoolYearPublicationState.UNPUBLISHED,
            scheduler_state_version=1,
        )
    )
    course = models.Course(organization_id=org.id, name="Curso Módulos", abbreviation="CM")
    subject = models.Subject(
        organization_id=org.id,
        name="UFCD Programação",
        room_type_id=await get_school_room_type_id(db_session, org.id, "Normal"),
    )
    other_subject = models.Subject(
        organization_id=org.id,
        name="UFCD Redes",
        room_type_id=await get_school_room_type_id(db_session, org.id, "Normal"),
    )
    room = models.Room(
        organization_id=org.id,
        name="Sala",
        capacity=30,
        room_type_id=await get_school_room_type_id(db_session, org.id, "Normal"),
    )
    db_session.add_all([course, subject, other_subject, room])
    await db_session.flush()
    class_without_teacher = models.Class(
        organization_id=org.id,
        course_id=course.id,
        name="10º CM A",
        size=20,
        grade_level=10,
        start_year=2025,
        end_year=2028,
    )
    class_with_teacher = models.Class(
        organization_id=org.id,
        course_id=course.id,
        name="10º CM B",
        size=20,
        grade_level=10,
        start_year=2025,
        end_year=2028,
    )
    module = models.Module(
        organization_id=org.id,
        subject_id=subject.id,
        name="M1",
        required_minutes=60,
        order=0,
    )
    other_module = models.Module(
        organization_id=org.id,
        subject_id=other_subject.id,
        name="R1",
        required_minutes=60,
        order=0,
    )
    db_session.add_all([class_without_teacher, class_with_teacher, module, other_module])
    await db_session.flush()
    teacher = await create_teacher_profile(
        db_session, organization_id=org.id, subject_ids=[other_subject.id]
    )
    link_without_teacher = models.ClassSubjectLink(
        organization_id=org.id,
        class_id=class_without_teacher.id,
        subject_id=subject.id,
        grade_level=10,
        teacher_id=None,
    )
    link_with_teacher = models.ClassSubjectLink(
        organization_id=org.id,
        class_id=class_with_teacher.id,
        subject_id=other_subject.id,
        grade_level=10,
        teacher_id=teacher.id,
    )
    db_session.add_all([link_without_teacher, link_with_teacher])
    await db_session.flush()

    service = PreflightService(db_session)
    report = await service.evaluate(
        organization_id=org.id,
        school_year_id=school_year.id,
        resolve_fingerprint=False,
    )

    # The blocker follows invalid_assignment_rows (unarchived class, current
    # grade) and applies regardless of teacher assignment.
    blockers = [issue for issue in report.issues if issue.code == "CLASS_SUBJECT_WITHOUT_MODULES"]
    assert len(blockers) == 2
    assert all(issue.severity == "BLOCKER" for issue in blockers)
    without_teacher = next(
        issue for issue in blockers if f"classes/{class_without_teacher.id}/" in issue.route
    )
    assert without_teacher.route == (
        f"/courses/{course.id}/classes/{class_without_teacher.id}/subjects"
    )
    assert without_teacher.message == (
        "A turma 10º CM A tem a disciplina UFCD Programação sem módulos selecionados. "
        "Remova a disciplina ou selecione pelo menos um módulo."
    )
    with_teacher = next(
        issue for issue in blockers if f"classes/{class_with_teacher.id}/" in issue.route
    )
    assert with_teacher.route == (f"/courses/{course.id}/classes/{class_with_teacher.id}/subjects")

    # Selecting a module clears the blocker for that link only.
    await db_session.execute(
        models.class_subject_module.insert().values(
            organization_id=org.id,
            class_subject_link_id=link_without_teacher.id,
            module_id=module.id,
        )
    )
    await db_session.flush()
    report = await service.evaluate(
        organization_id=org.id,
        school_year_id=school_year.id,
        resolve_fingerprint=False,
    )
    remaining = [issue for issue in report.issues if issue.code == "CLASS_SUBJECT_WITHOUT_MODULES"]
    assert len(remaining) == 1
    assert f"classes/{class_with_teacher.id}/" in remaining[0].route


def _class_blocker_routes(report) -> list[str]:
    return [issue.route for issue in report.issues if issue.code == "CLASS_WITHOUT_AVAILABILITY"]


async def test_preflight_blocks_a_class_that_submitted_with_no_block_marked(db_session):
    org, school_class, course, _link, _slots = await _seed_class_availability_preflight(
        db_session, suffix="allimpossible"
    )
    school_class.availability_submitted = True
    await db_session.flush()

    report = await PreflightService(db_session).evaluate(
        organization_id=org.id, resolve_fingerprint=False
    )

    blockers = [issue for issue in report.issues if issue.code == "CLASS_WITHOUT_AVAILABILITY"]
    assert len(blockers) == 1
    assert blockers[0].severity == "BLOCKER"
    assert blockers[0].message == (
        f"A turma {school_class.name} não tem nenhum bloco marcado na disponibilidade. "
        "Marque pelo menos um bloco como Aulas ou Adicionais."
    )
    assert blockers[0].route == f"/courses/{course.id}/classes/{school_class.id}"


async def test_preflight_blocks_a_teacher_that_submitted_with_no_block_marked(db_session):
    org, _school_class, _course, link, _slots = await _seed_class_availability_preflight(
        db_session, suffix="teacherallimpossible"
    )
    teacher = await db_session.get(models.Teacher, link.teacher_id)
    teacher.availability_submitted = True
    await db_session.flush()

    report = await PreflightService(db_session).evaluate(
        organization_id=org.id, resolve_fingerprint=False
    )

    blockers = [issue for issue in report.issues if issue.code == "MISSING_TEACHER_AVAILABILITY"]
    assert len(blockers) == 1
    assert blockers[0].severity == "BLOCKER"
    assert blockers[0].route == "/members"
    assert blockers[0].message == (
        f"Professores sem nenhum bloco marcado na disponibilidade: {teacher.name}. "
        "Marque pelo menos um bloco como Aulas ou Adicionais em "
        "Equipa > Editar disponibilidade."
    )


async def test_preflight_class_availability_needs_a_marked_block_and_an_assigned_teacher(
    db_session,
):
    org, school_class, _course, link, slots = await _seed_class_availability_preflight(
        db_session, suffix="partial"
    )
    school_class.availability_submitted = True
    await db_session.flush()

    async def blocker_routes() -> list[str]:
        report = await PreflightService(db_session).evaluate(
            organization_id=org.id, resolve_fingerprint=False
        )
        return _class_blocker_routes(report)

    assert await blocker_routes() == [
        f"/courses/{school_class.course_id}/classes/{school_class.id}"
    ]

    # An archived class keeps its rows but is not a generation input.
    school_class.is_archived = True
    await db_session.flush()
    assert await blocker_routes() == []

    school_class.is_archived = False
    await db_session.flush()

    # A class-subject link without a teacher is not an eligible generation input.
    original_teacher_id = link.teacher_id
    link.teacher_id = None
    await db_session.flush()
    assert await blocker_routes() == []

    link.teacher_id = original_teacher_id
    await db_session.flush()
    assert await blocker_routes() == [
        f"/courses/{school_class.course_id}/classes/{school_class.id}"
    ]

    # A single marked block is enough: the class is no longer blocked.
    db_session.add(
        models.ClassAvailability(
            organization_id=org.id,
            class_id=school_class.id,
            timeslot_id=slots[0].id,
            score=2,
        )
    )
    await db_session.flush()
    assert await blocker_routes() == []


async def _seed_school_with_a_running_year(db_session, *, suffix: str, module_minutes: int):
    """Generatable school whose year surrounds today, so the weekly pace is defined."""
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id=f"avail-warning-user-{suffix}",
        clerk_org_id=f"avail-warning-org-{suffix}",
        module_minutes=module_minutes,
    )
    today = date.today()
    seed.year.is_active = True
    seed.year.start_date = today - timedelta(days=30)
    seed.year.hard_end_date = today + timedelta(days=400)
    seed.year.preferred_end_date = today + timedelta(days=365)
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            school_start_date=seed.year.start_date,
            school_hard_end_date=seed.year.hard_end_date,
        )
    )
    await db_session.flush()
    teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    membership = await db_session.get(
        models.OrganizationMembership, teacher.organization_membership_id
    )
    membership.can_teach = True
    membership.lifecycle_status = models.MembershipLifecycleStatus.active
    await db_session.execute(
        insert(models.teacher_subject_link).values(
            organization_id=seed.organization.id,
            teacher_id=teacher.id,
            subject_id=seed.subject.id,
        )
    )
    await db_session.flush()
    return seed, teacher


async def _warnings(db_session, seed, code: str):
    report = await PreflightService(db_session).evaluate(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        resolve_fingerprint=False,
    )
    return report, [issue for issue in report.issues if issue.code == code]


async def test_preflight_warns_without_blocking_when_a_teacher_has_no_availability_proposal(
    db_session,
):
    seed, teacher = await _seed_school_with_a_running_year(
        db_session, suffix="missing", module_minutes=100
    )

    report, warnings = await _warnings(db_session, seed, "TEACHER_WITHOUT_AVAILABILITY")

    assert len(warnings) == 1
    assert warnings[0].severity == "WARNING"
    assert warnings[0].route == f"/members?teacher_id={teacher.id}&panel=availability"
    assert warnings[0].message == (
        f"O professor {teacher.name} ainda não tem proposta de disponibilidade "
        "e conta como disponível em todos os blocos."
    )
    assert "MISSING_TEACHER_AVAILABILITY" not in {issue.code for issue in report.issues}
    # The warning alone never blocks.
    assert _blockers(report) == []
    assert report.status == "READY_WITH_WARNINGS"


async def test_preflight_warns_when_a_submitted_teacher_marks_less_than_the_weekly_pace(
    db_session,
):
    seed, teacher = await _seed_school_with_a_running_year(
        db_session, suffix="short", module_minutes=300_000
    )
    teacher.availability_submitted = True
    slot = await db_session.scalar(
        select(models.Timeslot).where(models.Timeslot.organization_id == seed.organization.id)
    )
    db_session.add(
        models.Availability(
            organization_id=seed.organization.id,
            teacher_id=teacher.id,
            timeslot_id=slot.id,
            score=0,
        )
    )
    await db_session.flush()
    pace = next(
        item.required_weekly_hours
        for item in (await get_progression(db_session, seed.organization.id)).teachers
        if item.teacher_id == teacher.id
    )
    marked_minutes = (slot.end_time.hour * 60 + slot.end_time.minute) - (
        slot.start_time.hour * 60 + slot.start_time.minute
    )
    assert marked_minutes < pace * 60

    report, warnings = await _warnings(db_session, seed, "TEACHER_AVAILABILITY_SHORT")

    assert len(warnings) == 1
    assert warnings[0].severity == "WARNING"
    assert warnings[0].route == f"/members?teacher_id={teacher.id}&panel=availability"
    marked_text = f"{marked_minutes / 60:.1f}".replace(".", ",")
    pace_text = f"{pace:.1f}".replace(".", ",")
    assert warnings[0].message == (
        f"O professor {teacher.name} marcou {marked_text} h por semana "
        f"(Aulas e Adicionais) e precisa de {pace_text} h por semana para cumprir o plano."
    )
    assert "TEACHER_WITHOUT_AVAILABILITY" not in {issue.code for issue in report.issues}


async def _create_joint_scenario(
    db_session,
    *,
    suffix: str,
    sizes: tuple[int, ...] = (18, 15),
    room_capacity: int = 30,
    members: int | None = None,
):
    org, _ = await create_org_and_user(
        db_session,
        clerk_user_id=f"joint-{suffix}-user",
        clerk_org_id=f"joint-{suffix}-org",
    )
    course = models.Course(organization_id=org.id, name="Curso J", abbreviation="CJ")
    subject = models.Subject(
        organization_id=org.id,
        name="Português",
        room_type_id=await get_school_room_type_id(db_session, org.id, "Normal"),
    )
    db_session.add_all([course, subject])
    await db_session.flush()
    module = models.Module(
        organization_id=org.id,
        subject_id=subject.id,
        name="M1",
        required_minutes=60,
        order=0,
    )
    db_session.add(module)
    await db_session.flush()
    teacher = await create_teacher_profile(
        db_session, organization_id=org.id, subject_ids=[subject.id]
    )
    links = []
    for index, size in enumerate(sizes):
        school_class = models.Class(
            organization_id=org.id,
            course_id=course.id,
            name=f"Turma {index}",
            size=size,
            grade_level=10,
            start_year=2025,
            end_year=2028,
        )
        db_session.add(school_class)
        await db_session.flush()
        link = models.ClassSubjectLink(
            organization_id=org.id,
            class_id=school_class.id,
            subject_id=subject.id,
            grade_level=10,
            teacher_id=teacher.id,
        )
        db_session.add(link)
        await db_session.flush()
        links.append(link)
        await db_session.execute(
            models.class_subject_module.insert().values(
                organization_id=org.id,
                class_subject_link_id=link.id,
                module_id=module.id,
            )
        )
    room = models.Room(
        organization_id=org.id,
        name="Sala J",
        room_type_id=await get_school_room_type_id(db_session, org.id, "Normal"),
        capacity=room_capacity,
    )
    db_session.add(room)
    await db_session.flush()
    group = models.JointLessonGroup(organization_id=org.id, subject_id=subject.id)
    db_session.add(group)
    await db_session.flush()
    selected = links if members is None else links[:members]
    await db_session.execute(
        models.joint_lesson_group_member.insert().values(
            [
                {
                    "organization_id": org.id,
                    "group_id": group.id,
                    "class_subject_link_id": link.id,
                }
                for link in selected
            ]
        )
    )
    await db_session.execute(
        models.joint_lesson_group_module.insert().values(
            organization_id=org.id, group_id=group.id, module_id=module.id
        )
    )
    await db_session.flush()
    return org, subject, room


async def test_preflight_reports_joint_room_capacity(db_session):
    org, subject, room = await _create_joint_scenario(db_session, suffix="room")

    issues = await _validate_room_requirements(db_session, org.id)

    joint = [issue for issue in issues if issue.code == "JOINT_ROOM_CAPACITY"]
    assert len(joint) == 1
    assert joint[0].severity == "BLOCKER"
    assert joint[0].route == "/rooms"
    assert "33 lugares" in joint[0].message
    assert "Português" in joint[0].message

    room.capacity = 33
    await db_session.flush()
    assert [
        i
        for i in await _validate_room_requirements(db_session, org.id)
        if i.code == "JOINT_ROOM_CAPACITY"
    ] == []


async def test_preflight_reports_incomplete_joint_group(db_session):
    org, _subject, _room = await _create_joint_scenario(db_session, suffix="incomplete", members=1)

    issues = await _validate_room_requirements(db_session, org.id)

    incomplete = [issue for issue in issues if issue.code == "JOINT_GROUP_INCOMPLETE"]
    assert len(incomplete) == 1
    assert incomplete[0].severity == "BLOCKER"
    assert "menos de duas turmas ativas" in incomplete[0].message


async def test_preflight_blocks_a_teacher_whose_minimum_cannot_fit_the_visible_grid(db_session):
    org, _user, _mem = await _create_org_and_admin(
        db_session, "Presence Preflight School", "org_presence_preflight"
    )
    db_session.add(
        models.OrganizationSettings(
            organization_id=org.id,
            school_start_date=date(2025, 9, 15),
            school_hard_end_date=date(2026, 7, 31),
        )
    )
    blocks = [
        models.Timeslot(
            organization_id=org.id, day_of_week=0, start_time=time(9, 0), end_time=time(10, 0)
        ),
        models.Timeslot(
            organization_id=org.id, day_of_week=0, start_time=time(10, 0), end_time=time(11, 0)
        ),
        models.Timeslot(
            organization_id=org.id, day_of_week=0, start_time=time(11, 0), end_time=time(12, 0)
        ),
    ]
    db_session.add_all(blocks)
    teacher = await create_teacher_profile(db_session, organization_id=org.id, name="Mínimo Quatro")
    teacher.minimum_presence_hours = 4
    teacher.maximum_presence_gap_hours = 1
    course = models.Course(organization_id=org.id, name="Curso Presença", abbreviation="PRES")
    subject = models.Subject(
        organization_id=org.id,
        name="Disciplina Presença",
        room_type_id=await get_school_room_type_id(db_session, org.id, "Normal"),
    )
    db_session.add_all([course, subject])
    await db_session.flush()
    klass = models.Class(
        organization_id=org.id,
        name="Turma Presença",
        size=20,
        start_year=2025,
        end_year=2028,
        grade_level=10,
        course_id=course.id,
    )
    db_session.add(klass)
    await db_session.flush()
    db_session.add(
        models.ClassSubjectLink(
            organization_id=org.id,
            class_id=klass.id,
            subject_id=subject.id,
            grade_level=10,
            teacher_id=teacher.id,
        )
    )
    db_session.add(
        models.Room(
            organization_id=org.id,
            name="Sala Presença",
            capacity=30,
            room_type_id=await get_school_room_type_id(db_session, org.id, "Normal"),
        )
    )
    await db_session.commit()

    first = await PreflightService(db_session).evaluate(
        organization_id=org.id, resolve_fingerprint=False
    )
    blocked = [issue for issue in first.issues if issue.code == "TEACHER_PRESENCE_IMPOSSIBLE"]
    assert len(blocked) == 1
    assert blocked[0].severity == "BLOCKER"
    assert "Mínimo Quatro" in blocked[0].message
    assert "4 h" in blocked[0].message
    assert blocked[0].route == f"/members?teacher_id={teacher.id}&panel=availability"

    # A day with a fourth visible hour removes the blocker.
    db_session.add(
        models.Timeslot(
            organization_id=org.id, day_of_week=0, start_time=time(12, 0), end_time=time(13, 0)
        )
    )
    await db_session.commit()

    second = await PreflightService(db_session).evaluate(
        organization_id=org.id, resolve_fingerprint=False
    )
    assert "TEACHER_PRESENCE_IMPOSSIBLE" not in {issue.code for issue in second.issues}


async def test_preflight_reports_an_invalid_lunch_rule_instead_of_masking_it(db_session):
    org, _user, _mem = await _create_org_and_admin(
        db_session, "Invalid Lunch School", "org_invalid_lunch"
    )
    db_session.add(
        models.OrganizationSettings(
            organization_id=org.id,
            school_start_date=date(2025, 9, 15),
            school_hard_end_date=date(2026, 7, 31),
        )
    )
    db_session.add(
        models.OrganizationGridSettings(
            organization_id=org.id,
            lunch_window_start=time(14, 0),
            lunch_window_end=time(12, 0),
            lunch_min_duration_minutes=60,
        )
    )
    await db_session.commit()

    report = await PreflightService(db_session).evaluate(
        organization_id=org.id, resolve_fingerprint=False
    )

    blocker = [issue for issue in report.issues if issue.code == "INVALID_LUNCH_RULE"]
    assert len(blocker) == 1
    assert blocker[0].severity == "BLOCKER"
    assert blocker[0].route == "/config"
    assert "almoço" in blocker[0].message
    assert report.status == "BLOCKED"


async def test_preflight_accepts_a_normal_class_in_its_laboratory_home_room(db_session):
    """❌ S9/R12: a pré-verificação aceita Português na sala da turma de laboratório."""
    org, _ = await create_org_and_user(
        db_session,
        clerk_user_id="preflight-home-room-user",
        clerk_org_id="preflight-home-room-org",
    )
    normal_type = await db_session.scalar(
        select(models.SchoolRoomType).where(
            models.SchoolRoomType.organization_id == org.id,
            models.SchoolRoomType.is_normal.is_(True),
        )
    )
    laboratory_type = await db_session.scalar(
        select(models.SchoolRoomType).where(
            models.SchoolRoomType.organization_id == org.id,
            models.SchoolRoomType.name == "Laboratório",
        )
    )
    course = models.Course(organization_id=org.id, name="Curso Casa", abbreviation="CC")
    subject = models.Subject(
        organization_id=org.id,
        name="Português",
        room_type_id=normal_type.id,
    )
    db_session.add_all([course, subject])
    await db_session.flush()
    school_class = models.Class(
        organization_id=org.id,
        course_id=course.id,
        name="Turma Casa",
        size=20,
        grade_level=10,
        start_year=2025,
        end_year=2028,
    )
    db_session.add(school_class)
    await db_session.flush()
    db_session.add(
        models.Module(
            organization_id=org.id,
            subject_id=subject.id,
            name="Módulo",
            required_minutes=60,
            order=0,
        )
    )
    teacher = await create_teacher_profile(
        db_session, organization_id=org.id, subject_ids=[subject.id]
    )
    db_session.add(
        models.ClassSubjectLink(
            organization_id=org.id,
            class_id=school_class.id,
            subject_id=subject.id,
            grade_level=10,
            teacher_id=teacher.id,
        )
    )
    laboratory = models.Room(
        organization_id=org.id,
        name="L-03",
        capacity=30,
        room_type_id=laboratory_type.id,
    )
    db_session.add(laboratory)
    await db_session.flush()

    without_home_room = await _validate_room_requirements(db_session, org.id)
    assert [issue.code for issue in without_home_room] == ["NO_ELIGIBLE_ROOM"]

    school_class.home_room_id = laboratory.id
    await db_session.flush()

    assert await _validate_room_requirements(db_session, org.id) == []


async def _short_case(db_session, suffix: str, rows: list[tuple[int, int]], alternating: bool):
    """Teacher on the single weekly block pair with (week, score) marks; returns warnings and minutes."""
    seed, teacher = await _seed_school_with_a_running_year(
        db_session, suffix=suffix, module_minutes=300_000
    )
    teacher.availability_submitted = True
    if alternating:
        teacher.availability_alternation_start = date.today()
    slot = (
        await db_session.scalars(
            select(models.Timeslot)
            .where(models.Timeslot.organization_id == seed.organization.id)
            .order_by(models.Timeslot.id)
        )
    ).first()
    for week, score in rows:
        db_session.add(
            models.Availability(
                organization_id=seed.organization.id,
                teacher_id=teacher.id,
                timeslot_id=slot.id,
                week=week,
                score=score,
            )
        )
    await db_session.flush()
    minutes = (slot.end_time.hour * 60 + slot.end_time.minute) - (
        slot.start_time.hour * 60 + slot.start_time.minute
    )
    _, warnings = await _warnings(db_session, seed, "TEACHER_AVAILABILITY_SHORT")
    return warnings, minutes


async def test_short_warning_averages_the_two_alternation_weeks(db_session):
    warnings, minutes = await _short_case(
        db_session, "avg", rows=[(1, 2), (2, 0)], alternating=True
    )
    # Week 1 and week 2 each hold one block: the average is one block, not two.
    assert f"marcou {f'{minutes / 60:.1f}'.replace('.', ',')} h por semana" in warnings[0].message


async def test_short_warning_counts_a_week_without_marks_as_zero(db_session):
    warnings, minutes = await _short_case(db_session, "avg0", rows=[(1, 2)], alternating=True)
    assert f"marcou {f'{minutes / 120:.2f}'[:3].replace('.', ',')} h" in warnings[0].message


async def test_cargos_minutes_are_not_counted_as_availability(db_session):
    warnings, _ = await _short_case(db_session, "cargos", rows=[(1, 3)], alternating=False)
    assert "marcou 0,0 h por semana" in warnings[0].message
