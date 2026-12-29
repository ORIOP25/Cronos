from contextlib import contextmanager
from datetime import UTC, date, datetime, time
from types import SimpleNamespace

from sqlalchemy import delete, event, select, update

from app import models, schemas
from app.scheduler.domain.demand import ExecutionEntry, ModuleCredit
from app.scheduler.infrastructure.curriculum import sync_curricular_projection
from app.scheduler.infrastructure.models import CurricularRequirement, SchedulerLessonLogV1
from app.scheduler.infrastructure.operations import week_schedule
from app.scheduler.infrastructure.progress import (
    load_executed_minutes,
    load_execution_entries_by_assignment,
    record_execution,
)
from app.services import (
    bulk_import_service,
    class_service,
    dashboard_service,
    member_service,
    room_service,
    room_type_service,
    teacher_service,
)
from tests._support.db_fixtures import (
    TestingSessionLocal,
    create_org_and_user,
    create_teacher_profile,
    get_school_room_type_id,
)
from tests._support.scheduler_v1 import (
    add_class_sharing_subject,
    add_lesson,
    add_version,
    lesson_interval,
    seed_generatable_school,
    seed_v1_assignment,
)


@contextmanager
def _statement_counter(db):
    statements: list[str] = []
    engine = db.get_bind()

    def record(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


def _teacher(db, organization: models.Organization) -> models.Teacher:
    account = models.User(email="query-budget@test.invalid", name="Query Budget")
    db.add(account)
    db.flush()
    membership = models.OrganizationMembership(
        organization_id=organization.id,
        account_id=account.id,
        organization_display_name="Query Budget",
        lifecycle_status=models.MembershipLifecycleStatus.active,
        access_status=models.MembershipAccessStatus.none,
        teacher_access_mode=models.TeacherAccessMode.scheduler_only,
        can_admin=False,
        can_teach=True,
    )
    db.add(membership)
    db.flush()
    teacher = models.Teacher(
        organization_id=organization.id,
        organization_membership_id=membership.id,
    )
    db.add(teacher)
    db.flush()
    return teacher


def test_dashboard_uses_at_most_four_statements(sync_db):
    organization = models.Organization(name="Dashboard Budget", plan_status="active")
    sync_db.add(organization)
    sync_db.flush()
    organization_id = organization.id
    sync_db.commit()

    with _statement_counter(sync_db) as statements:
        dashboard_service.get_dashboard_summary_sync(
            sync_db,
            organization_id,
            bases=schemas.BasesReadinessResponse(
                percentage=0,
                depth=0,
                complete=False,
            ),
            prevalidation=schemas.PreflightReport(status="BLOCKED"),
            debt_summary=schemas.DebtSummary(as_of_date=date(2026, 4, 20)),
        )

    assert len(statements) <= 4


async def test_teacher_history_detection_uses_one_statement(db_session):
    organization = models.Organization(name="History Budget", plan_status="active")
    db_session.add(organization)
    await db_session.flush()
    teacher = await db_session.run_sync(lambda db: _teacher(db, organization))
    await db_session.commit()
    engine = db_session.get_bind()
    statements: list[str] = []

    def record(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        history = await member_service._teacher_ids_with_history(
            db_session,
            organization.id,
            [teacher.id],
        )
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert history == set()
    assert len(statements) == 1


async def test_week_schedule_without_a_published_year_uses_one_statement(db_session):
    organization = models.Organization(name="Week Budget", plan_status="active")
    db_session.add(organization)
    await db_session.flush()
    organization_id = organization.id
    await db_session.commit()

    with _statement_counter(db_session) as statements:
        rows = await week_schedule(
            db_session,
            organization_id,
            week_start=date(2026, 4, 20),
            class_id=None,
            teacher_id=999_999,
        )

    assert rows is None
    assert len(statements) == 1


async def test_teacher_profile_update_without_changes_skips_scheduler_references(
    db_session, monkeypatch
):
    organization, admin_user = await create_org_and_user(
        db_session,
        clerk_user_id="sync_no_change_admin",
        clerk_org_id="sync_no_change_org",
    )
    admin = await db_session.scalar(
        select(models.OrganizationMembership).where(
            models.OrganizationMembership.organization_id == organization.id,
            models.OrganizationMembership.account_id == admin_user.id,
        )
    )
    subject = models.Subject(
        organization_id=organization.id,
        name="Sub",
        room_type_id=await get_school_room_type_id(db_session, organization.id, "Normal"),
    )
    db_session.add(subject)
    member = models.OrganizationMembership(
        organization_id=organization.id,
        account_id=None,
        organization_display_name="Prof Sem Mudança",
        lifecycle_status=models.MembershipLifecycleStatus.active,
        access_status=models.MembershipAccessStatus.none,
        teacher_access_mode=models.TeacherAccessMode.scheduler_only,
        can_admin=False,
        can_teach=True,
    )
    db_session.add(member)
    await db_session.flush()
    await create_teacher_profile(
        db_session,
        organization_id=organization.id,
        organization_membership_id=member.id,
        subject_ids=[subject.id],
    )
    await db_session.commit()

    async def unexpected(*_args, **_kwargs):
        raise AssertionError("A no-op teacher profile update must not look up references.")

    monkeypatch.setattr(member_service, "_teacher_ids_with_scheduler_references", unexpected)

    await member_service._sync_teacher_profile(
        db_session,
        member,
        capabilities={models.MembershipCapability.teacher},
        subject_ids=[subject.id],
        current_admin=SimpleNamespace(membership_id=admin.id),
        previous_can_teach=True,
    )
    await db_session.flush()


async def _teacher_with_own_membership(db_session, suffix: str):
    organization, admin_user = await create_org_and_user(
        db_session,
        clerk_user_id=f"member_query_admin_{suffix}",
        clerk_org_id=f"member_query_org_{suffix}",
    )
    admin = await db_session.scalar(
        select(models.OrganizationMembership).where(
            models.OrganizationMembership.organization_id == organization.id,
            models.OrganizationMembership.account_id == admin_user.id,
        )
    )
    member = models.OrganizationMembership(
        organization_id=organization.id,
        account_id=None,
        organization_display_name=f"Prof {suffix}",
        lifecycle_status=models.MembershipLifecycleStatus.active,
        access_status=models.MembershipAccessStatus.none,
        teacher_access_mode=models.TeacherAccessMode.scheduler_only,
        can_admin=False,
        can_teach=True,
    )
    db_session.add(member)
    await db_session.flush()
    room_type_id = await get_school_room_type_id(db_session, organization.id, "Normal")
    subject_a = models.Subject(
        organization_id=organization.id, name=f"Sub A {suffix}", room_type_id=room_type_id
    )
    subject_b = models.Subject(
        organization_id=organization.id, name=f"Sub B {suffix}", room_type_id=room_type_id
    )
    db_session.add_all((subject_a, subject_b))
    await db_session.flush()
    teacher = await create_teacher_profile(
        db_session,
        organization_id=organization.id,
        organization_membership_id=member.id,
        subject_ids=[subject_a.id],
    )
    return organization, admin_user, admin, member, teacher, subject_a, subject_b


async def test_teacher_profile_removal_keeps_a_teacher_with_availability_history(db_session):
    (
        organization,
        admin_user,
        admin,
        member,
        teacher,
        _subject_a,
        _subject_b,
    ) = await _teacher_with_own_membership(db_session, "history")
    timeslot = models.Timeslot(
        organization_id=organization.id, day_of_week=0, start_time=time(9, 0), end_time=time(9, 50)
    )
    db_session.add(timeslot)
    await db_session.flush()
    db_session.add(
        models.Availability(
            organization_id=organization.id,
            teacher_id=teacher.id,
            timeslot_id=timeslot.id,
            score=2,
        )
    )
    await db_session.commit()

    await member_service._sync_teacher_profile(
        db_session,
        member,
        capabilities=set(),
        subject_ids=None,
        current_admin=SimpleNamespace(membership_id=admin.id),
        previous_can_teach=False,
        record_change=False,
    )
    await db_session.flush()

    assert (
        await db_session.scalar(select(models.Teacher.id).where(models.Teacher.id == teacher.id))
        == teacher.id
    )


async def test_teacher_profile_removal_deletes_a_teacher_without_history(db_session):
    (
        _organization,
        _admin_user,
        admin,
        member,
        teacher,
        _subject_a,
        _subject_b,
    ) = await _teacher_with_own_membership(db_session, "no_history")
    await db_session.commit()

    await member_service._sync_teacher_profile(
        db_session,
        member,
        capabilities=set(),
        subject_ids=None,
        current_admin=SimpleNamespace(membership_id=admin.id),
        previous_can_teach=False,
        record_change=False,
    )
    await db_session.flush()

    assert (
        await db_session.scalar(select(models.Teacher.id).where(models.Teacher.id == teacher.id))
        is None
    )


async def test_update_member_returns_fresh_subjects_without_an_intermediate_select(db_session):
    (
        organization,
        admin_user,
        admin,
        member,
        teacher,
        _subject_a,
        subject_b,
    ) = await _teacher_with_own_membership(db_session, "subject_update")
    await db_session.commit()
    initial_lock_version = member.lock_version
    actor = SimpleNamespace(
        membership_id=admin.id,
        account_id=admin_user.id,
        organization_id=organization.id,
        can_admin=True,
        can_teach=False,
        teacher_id=None,
    )
    statements: list[str] = []
    engine = db_session.get_bind()

    def record(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        updated = await member_service.update_member(
            db_session,
            member.id,
            schemas.MemberUpdate(subject_ids=[subject_b.id]),
            organization_id=organization.id,
            current_admin=actor,
        )
    finally:
        event.remove(engine, "before_cursor_execute", record)

    membership_selects = [
        statement
        for statement in statements
        if statement.lstrip().lower().startswith("select organization_membership.")
    ]
    assert len(membership_selects) == 2
    assert updated.subject_ids == [subject_b.id]
    assert updated.teacher_id == teacher.id
    assert updated.lock_version == initial_lock_version + 1


async def test_update_member_with_account_returns_it_loaded_in_the_response(db_session):
    (
        organization,
        admin_user,
        admin,
        member,
        teacher,
        _subject_a,
        subject_b,
    ) = await _teacher_with_own_membership(db_session, "account_update")
    account = models.User(
        email="prof.account@example.com",
        name="Prof Account",
        clerk_user_id="user_prof_account",
    )
    db_session.add(account)
    await db_session.flush()
    member.account_id = account.id
    member.access_status = models.MembershipAccessStatus.active
    member.clerk_membership_id = "mem_account_update"
    member.teacher_access_mode = models.TeacherAccessMode.platform
    await db_session.commit()
    actor = SimpleNamespace(
        membership_id=admin.id,
        account_id=admin_user.id,
        organization_id=organization.id,
        can_admin=True,
        can_teach=False,
        teacher_id=None,
    )

    updated = await member_service.update_member(
        db_session,
        member.id,
        schemas.MemberUpdate(
            capabilities=["teacher"],
            teacher_access_mode="platform",
            subject_ids=[subject_b.id],
            lock_version=member.lock_version,
        ),
        organization_id=organization.id,
        current_admin=actor,
    )

    assert updated.email == "prof.account@example.com"
    assert updated.clerk_user_id == "user_prof_account"
    assert updated.subject_ids == [subject_b.id]
    assert updated.teacher_id == teacher.id


async def test_patch_member_endpoint_returns_the_linked_account_without_lazy_loading(
    async_client, clerk_admin_headers, db_session
):
    organization = await db_session.scalar(
        select(models.Organization).where(models.Organization.clerk_org_id == "org_test_001")
    )
    account = models.User(
        email="patch.account@example.com",
        name="Patch Account",
        clerk_user_id="user_patch_account",
    )
    db_session.add(account)
    await db_session.flush()
    member = models.OrganizationMembership(
        organization_id=organization.id,
        account_id=account.id,
        organization_display_name="Patch Account",
        lifecycle_status=models.MembershipLifecycleStatus.active,
        access_status=models.MembershipAccessStatus.active,
        teacher_access_mode=models.TeacherAccessMode.platform,
        can_admin=False,
        can_teach=True,
        clerk_membership_id="mem_patch_account",
    )
    db_session.add(member)
    await db_session.flush()
    room_type_id = await get_school_room_type_id(db_session, organization.id, "Normal")
    subject_a = models.Subject(
        organization_id=organization.id, name="Patch A", room_type_id=room_type_id
    )
    subject_b = models.Subject(
        organization_id=organization.id, name="Patch B", room_type_id=room_type_id
    )
    db_session.add_all((subject_a, subject_b))
    await db_session.flush()
    teacher = await create_teacher_profile(
        db_session,
        organization_id=organization.id,
        organization_membership_id=member.id,
        subject_ids=[subject_a.id],
    )
    lock_version = member.lock_version
    await db_session.commit()

    response = await async_client.patch(
        f"/api/v1/members/{member.id}",
        headers=clerk_admin_headers,
        json={
            "capabilities": ["teacher"],
            "teacher_access_mode": "platform",
            "subject_ids": [subject_b.id],
            "lock_version": lock_version,
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["email"] == "patch.account@example.com"
    assert body["clerk_user_id"] == "user_patch_account"
    assert body["subject_ids"] == [subject_b.id]
    assert body["teacher_id"] == teacher.id


async def test_patch_founder_adding_teacher_returns_the_linked_account(
    async_client, clerk_admin_headers, db_session
):
    organization = await db_session.scalar(
        select(models.Organization).where(models.Organization.clerk_org_id == "org_test_001")
    )
    account = models.User(
        email="founder.patch@example.com",
        name="Founder Patch",
        clerk_user_id="user_founder_patch",
    )
    db_session.add(account)
    await db_session.flush()
    founder = models.OrganizationMembership(
        organization_id=organization.id,
        account_id=account.id,
        organization_display_name="Founder Patch",
        lifecycle_status=models.MembershipLifecycleStatus.active,
        access_status=models.MembershipAccessStatus.active,
        teacher_access_mode=None,
        can_admin=True,
        can_teach=False,
        clerk_membership_id="mem_founder_patch",
    )
    db_session.add(founder)
    await db_session.flush()
    subject = models.Subject(
        organization_id=organization.id,
        name="Founder Subject",
        room_type_id=await get_school_room_type_id(db_session, organization.id, "Normal"),
    )
    db_session.add(subject)
    lock_version = founder.lock_version
    await db_session.commit()

    response = await async_client.patch(
        f"/api/v1/members/{founder.id}",
        headers=clerk_admin_headers,
        json={
            "capabilities": ["admin", "teacher"],
            "teacher_access_mode": "platform",
            "subject_ids": [subject.id],
            "lock_version": lock_version,
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["email"] == "founder.patch@example.com"
    assert body["clerk_user_id"] == "user_founder_patch"
    assert body["teacher_id"] is not None
    assert body["subject_ids"] == [subject.id]


async def test_load_member_after_expire_sees_a_removed_teacher_profile(db_session):
    (
        organization,
        _admin_user,
        admin,
        member,
        teacher,
        _subject_a,
        _subject_b,
    ) = await _teacher_with_own_membership(db_session, "removed_profile")
    await db_session.commit()
    loaded = await member_service._load_member(db_session, organization.id, member.id)
    assert loaded.teacher_profile is not None
    assert loaded.teacher_profile.id == teacher.id

    await member_service._sync_teacher_profile(
        db_session,
        loaded,
        capabilities=set(),
        subject_ids=None,
        current_admin=SimpleNamespace(membership_id=admin.id),
        previous_can_teach=False,
        record_change=False,
    )
    await db_session.flush()
    member_id = loaded.id
    member_service._expire_member_for_reload(db_session, loaded)
    refreshed = await member_service._load_member(db_session, organization.id, member_id)

    assert refreshed.teacher_profile is None


async def test_bulk_import_snapshot_does_not_load_teacher_subjects(db_session):
    organization, _admin_user = await create_org_and_user(
        db_session,
        clerk_user_id="bulk_snapshot_admin",
        clerk_org_id="bulk_snapshot_org",
    )
    subject = models.Subject(
        organization_id=organization.id,
        name="Sub",
        room_type_id=await get_school_room_type_id(db_session, organization.id, "Normal"),
    )
    db_session.add(subject)
    await db_session.flush()
    await create_teacher_profile(
        db_session, organization_id=organization.id, subject_ids=[subject.id]
    )
    await db_session.commit()

    with _statement_counter(db_session) as statements:
        snapshot = await bulk_import_service.load_snapshot(db_session, organization.id)

    assert snapshot.teachers
    assert not any("teacher_subject_link" in statement.lower() for statement in statements)


async def test_week_schedule_reads_curricular_requirements_once(db_session):
    seed = await seed_v1_assignment(db_session)
    version = await add_version(db_session, seed, status="ACTIVE")
    day = date(2026, 9, 21)
    start, end = lesson_interval(day, 9)
    await add_lesson(
        db_session,
        seed,
        version,
        stable_key="budget-lesson",
        school_date=day,
        start=start,
        end=end,
    )
    await db_session.commit()

    with _statement_counter(db_session) as statements:
        slots = await week_schedule(
            db_session,
            seed.organization.id,
            week_start=day,
            class_id=None,
            teacher_id=None,
            now_utc=datetime(2026, 9, 21, 8, tzinfo=UTC),
        )

    assert slots is not None
    requirement_reads = [
        statement for statement in statements if "from curricular_requirement" in statement.lower()
    ]
    assert len(requirement_reads) == 1


async def test_execution_readers_keep_reversals_and_retired_modules(db_session):
    seed = await seed_v1_assignment(db_session, module_minutes=1500)
    await db_session.commit()
    moment = datetime(2026, 9, 22, 10, tzinfo=UTC)
    await record_execution(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        ExecutionEntry(
            "manual:1",
            1,
            seed.membership.id,
            "Initial",
            (ModuleCredit(seed.module.id, 90),),
            recorded_at=moment,
        ),
        planning_relevant=True,
    )
    await db_session.commit()
    await db_session.execute(
        update(CurricularRequirement)
        .where(
            CurricularRequirement.assignment_id == seed.assignment.id,
            CurricularRequirement.module_id == seed.module.id,
        )
        .values(planned=False)
    )
    await db_session.execute(
        delete(models.class_subject_module).where(
            models.class_subject_module.c.organization_id == seed.organization.id,
            models.class_subject_module.c.module_id == seed.module.id,
        )
    )
    await db_session.commit()
    await record_execution(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        ExecutionEntry(
            "manual:1",
            2,
            seed.membership.id,
            "Partial reversal",
            (ModuleCredit(seed.module.id, -40),),
            reversal_of=("manual:1", 1),
            recorded_at=moment,
        ),
        planning_relevant=True,
    )
    await db_session.commit()

    entries = await load_execution_entries_by_assignment(
        db_session, seed.organization.id, [seed.assignment.id]
    )
    assert [
        (entry.origin, entry.revision, entry.credits, entry.reversal_of)
        for entry in entries[seed.assignment.id]
    ] == [
        ("manual:1", 1, (ModuleCredit(seed.module.id, 90),), None),
        (
            "manual:1",
            2,
            (ModuleCredit(seed.module.id, -40),),
            ("manual:1", 1),
        ),
    ]
    executed = await load_executed_minutes(db_session, seed.organization.id, [seed.assignment.id])
    assert executed == {seed.assignment.id: {seed.module.id: 50}}


async def test_dashboard_overview_counts_pending_v1_occurrences(db_session):
    seed = await seed_v1_assignment(db_session)
    version = await add_version(db_session, seed)
    today = date(2026, 9, 22)
    for index, (day, decision) in enumerate(
        ((today, None), (today, "GAP"), (date(2026, 9, 21), None))
    ):
        start, end = lesson_interval(day, 9 + index)
        lesson = await add_lesson(
            db_session,
            seed,
            version,
            stable_key=f"alert-{index}",
            school_date=day,
            start=start,
            end=end,
        )
        db_session.add(
            SchedulerLessonLogV1(
                organization_id=seed.organization.id,
                school_year_id=seed.year.id,
                lesson_id=lesson.id,
                status="OCCURRENCE",
                decision=decision,
                decided_at=end if decision else None,
                decided_by_membership_id=seed.membership.id if decision else None,
                logged_by_membership_id=seed.membership.id,
                logged_at=end,
                created_at=end,
                updated_at=end,
            )
        )
    await db_session.commit()

    alerts, _, _, _ = await db_session.run_sync(
        lambda db: dashboard_service._get_overview(db, seed.organization.id, today)
    )

    assert alerts.pending_occurrences_today == 1
    assert alerts.pending_occurrences_total == 2
    assert alerts.pending_occurrences_upcoming == 1
    assert alerts.oldest_pending_occurrence_date == date(2026, 9, 21)
    assert alerts.oldest_pending_lesson_date is None


async def test_dashboard_class_progress_uses_v1_execution_credits(db_session):
    seed = await seed_v1_assignment(db_session, module_minutes=120)
    await record_execution(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        ExecutionEntry(
            "dashboard:lesson",
            1,
            seed.membership.id,
            "Confirmed",
            (ModuleCredit(seed.module.id, 60),),
            recorded_at=datetime(2026, 9, 22, 12, tzinfo=UTC),
        ),
        planning_relevant=False,
    )
    db_session.add(
        models.ProgressLedgerEntry(
            organization_id=seed.organization.id,
            source_type="MANUAL_ADJUSTMENT",
            source_id=seed.class_.id,
            class_id=seed.class_.id,
            module_id=seed.module.id,
            completed_minutes_delta=600,
            debt_minutes_delta=0,
            idempotency_key="retired-progress",
        )
    )
    await db_session.commit()

    progress = await db_session.run_sync(
        lambda db: dashboard_service._get_class_progress(db, seed.organization.id)
    )

    assert len(progress) == 1
    assert progress[0].class_id == seed.class_.id
    assert progress[0].completed_hours == 1.0
    assert progress[0].total_hours == 2.0
    assert progress[0].overall_percentage == 50.0


async def test_dashboard_class_progress_counts_only_selected_modules(db_session):
    seed = await seed_v1_assignment(db_session, module_minutes=120)
    link = await db_session.scalar(
        select(models.ClassSubjectLink).where(
            models.ClassSubjectLink.organization_id == seed.organization.id
        )
    )
    module_two = models.Module(
        organization_id=seed.organization.id,
        subject_id=seed.subject.id,
        name="Module Two",
        required_minutes=60,
        order=2,
    )
    db_session.add(module_two)
    await db_session.flush()
    requirement_two = CurricularRequirement(
        organization_id=seed.organization.id,
        assignment_id=seed.assignment.id,
        module_id=module_two.id,
        sequence=module_two.order + 1,
        required_minutes=60,
    )
    db_session.add(requirement_two)
    # The canonical reconciliation runs with autoflush disabled, so the row must
    # be visible before record_execution.
    await db_session.flush()
    await db_session.execute(
        models.class_subject_module.insert().values(
            organization_id=seed.organization.id,
            class_subject_link_id=link.id,
            module_id=module_two.id,
        )
    )
    await record_execution(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        ExecutionEntry(
            "dashboard:first",
            1,
            seed.membership.id,
            "Confirmed",
            (ModuleCredit(seed.module.id, 60),),
            recorded_at=datetime(2026, 9, 22, 12, tzinfo=UTC),
        ),
        planning_relevant=False,
    )
    await record_execution(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        ExecutionEntry(
            "dashboard:second",
            2,
            seed.membership.id,
            "Confirmed",
            (ModuleCredit(module_two.id, 30),),
            recorded_at=datetime(2026, 9, 23, 12, tzinfo=UTC),
        ),
        planning_relevant=False,
    )
    await db_session.commit()

    progress = await db_session.run_sync(
        lambda db: dashboard_service._get_class_progress(db, seed.organization.id)
    )
    assert progress[0].completed_hours == 1.5
    assert progress[0].total_hours == 3.0

    # A retired module projected as planned = false leaves numerator and
    # denominator, even though its execution credits remain in the ledger.
    requirement_two.planned = False
    await db_session.execute(
        delete(models.class_subject_module).where(
            models.class_subject_module.c.organization_id == seed.organization.id,
            models.class_subject_module.c.class_subject_link_id == link.id,
            models.class_subject_module.c.module_id == module_two.id,
        )
    )
    await db_session.flush()
    progress = await db_session.run_sync(
        lambda db: dashboard_service._get_class_progress(db, seed.organization.id)
    )
    assert progress[0].completed_hours == 1.0
    assert progress[0].total_hours == 2.0

    # Deselecting before the next projection: the stale requirement is still
    # planned = true, but the dashboard must already stop counting the module.
    await db_session.execute(
        delete(models.class_subject_module).where(
            models.class_subject_module.c.organization_id == seed.organization.id,
            models.class_subject_module.c.class_subject_link_id == link.id,
            models.class_subject_module.c.module_id == seed.module.id,
        )
    )
    await db_session.flush()
    progress = await db_session.run_sync(
        lambda db: dashboard_service._get_class_progress(db, seed.organization.id)
    )
    assert progress[0].completed_hours == 0.0
    assert progress[0].total_hours == 0.0


async def test_dashboard_counts_selected_module_without_a_projected_requirement(db_session):
    seed = await seed_v1_assignment(db_session, module_minutes=120)
    link = await db_session.scalar(
        select(models.ClassSubjectLink).where(
            models.ClassSubjectLink.organization_id == seed.organization.id
        )
    )
    # A newly selected module whose requirement was never projected: the class
    # API already counts it, so the dashboard must too (catalogue denominator).
    module_two = models.Module(
        organization_id=seed.organization.id,
        subject_id=seed.subject.id,
        name="Module Two",
        required_minutes=60,
        order=2,
    )
    db_session.add(module_two)
    await db_session.flush()
    await db_session.execute(
        models.class_subject_module.insert().values(
            organization_id=seed.organization.id,
            class_subject_link_id=link.id,
            module_id=module_two.id,
        )
    )
    await db_session.commit()

    progress = await db_session.run_sync(
        lambda db: dashboard_service._get_class_progress(db, seed.organization.id)
    )
    assert progress[0].total_hours == 3.0
    assert progress[0].completed_hours == 0.0

    details = await class_service.get_class_full_details(
        db_session, seed.class_.id, seed.organization.id
    )
    assert sum(subject["total_hours"] for subject in details["subjects"]) == (
        progress[0].total_hours
    )


async def test_dashboard_resumes_history_when_a_retired_module_is_reselected(db_session):
    seed = await seed_v1_assignment(db_session, module_minutes=120)
    link = await db_session.scalar(
        select(models.ClassSubjectLink).where(
            models.ClassSubjectLink.organization_id == seed.organization.id
        )
    )
    module_two = models.Module(
        organization_id=seed.organization.id,
        subject_id=seed.subject.id,
        name="Module Two",
        required_minutes=60,
        order=2,
    )
    db_session.add(module_two)
    await db_session.flush()
    await db_session.execute(
        models.class_subject_module.insert().values(
            organization_id=seed.organization.id,
            class_subject_link_id=link.id,
            module_id=module_two.id,
        )
    )
    # Build the real projection state: both modules selected, planned = true.
    await sync_curricular_projection(db_session, seed.organization.id, seed.year)
    await db_session.flush()
    await record_execution(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        ExecutionEntry(
            "dashboard:first",
            1,
            seed.membership.id,
            "Confirmed",
            (ModuleCredit(seed.module.id, 60),),
            recorded_at=datetime(2026, 9, 22, 12, tzinfo=UTC),
        ),
        planning_relevant=False,
    )
    await record_execution(
        db_session,
        seed.organization.id,
        seed.year.id,
        seed.assignment.id,
        ExecutionEntry(
            "dashboard:second",
            2,
            seed.membership.id,
            "Confirmed",
            (ModuleCredit(module_two.id, 30),),
            recorded_at=datetime(2026, 9, 23, 12, tzinfo=UTC),
        ),
        planning_relevant=False,
    )
    requirement_one = await db_session.scalar(
        select(CurricularRequirement).where(
            CurricularRequirement.assignment_id == seed.assignment.id,
            CurricularRequirement.module_id == seed.module.id,
        )
    )
    assert requirement_one.planned is True

    # Retire the credited module exactly as the projection does: its
    # requirement stays replayable as planned = false.
    await db_session.execute(
        delete(models.class_subject_module).where(
            models.class_subject_module.c.organization_id == seed.organization.id,
            models.class_subject_module.c.class_subject_link_id == link.id,
            models.class_subject_module.c.module_id == seed.module.id,
        )
    )
    await sync_curricular_projection(db_session, seed.organization.id, seed.year)
    await db_session.flush()
    await db_session.refresh(requirement_one)
    assert requirement_one.planned is False

    retired = await db_session.run_sync(
        lambda db: dashboard_service._get_class_progress(db, seed.organization.id)
    )
    assert retired[0].completed_hours == 0.5
    assert retired[0].total_hours == 1.0

    # Reselect before the next generation: the live selection is authoritative,
    # so the totals and the historical numerator come back immediately.
    await db_session.execute(
        models.class_subject_module.insert().values(
            organization_id=seed.organization.id,
            class_subject_link_id=link.id,
            module_id=seed.module.id,
        )
    )
    await db_session.flush()
    restored = await db_session.run_sync(
        lambda db: dashboard_service._get_class_progress(db, seed.organization.id)
    )
    assert restored[0].completed_hours == 1.5
    assert restored[0].total_hours == 3.0

    details = await class_service.get_class_full_details(
        db_session, seed.class_.id, seed.organization.id
    )
    assert sum(subject["total_hours"] for subject in details["subjects"]) == (
        restored[0].total_hours
    )
    assert sum(subject["completed_hours"] for subject in details["subjects"]) == (
        restored[0].completed_hours
    )


async def test_async_dashboard_summary_uses_bounded_statements(db_session):
    organization = models.Organization(
        name="Dashboard Async Budget",
        plan_status="active",
        first_real_schedule_approved_at=None,
    )
    db_session.add(organization)
    await db_session.flush()

    engine = db_session.get_bind()
    statements: list[str] = []

    def record(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        summary = await dashboard_service.get_dashboard_summary(
            db_session,
            organization.id,
        )
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert summary.bases is not None
    assert summary.bases.fingerprint is None
    assert summary.prevalidation is not None
    assert summary.prevalidation.fingerprint is None
    # Ensure fingerprint generation is excluded and queries remain strictly bounded
    assert len(statements) <= 20


async def test_populated_dashboard_skips_fingerprints_with_bounded_queries(db_session, monkeypatch):
    organization = models.Organization(
        name="Populated Dashboard Budget",
        plan_status="active",
        foundation_status=models.OrganizationFoundationStatus.COMPLETED,
        foundation_completed_at=datetime(2026, 1, 1),
        first_real_schedule_approved_at=None,
    )
    db_session.add(organization)
    await db_session.flush()
    await room_type_service.ensure_initial_room_types(db_session, organization.id)
    normal_room_type_id = await db_session.scalar(
        select(models.SchoolRoomType.id).where(
            models.SchoolRoomType.organization_id == organization.id,
            models.SchoolRoomType.is_normal.is_(True),
        )
    )
    timeslot = models.Timeslot(
        organization_id=organization.id,
        day_of_week=0,
        start_time=time(8, 30),
        end_time=time(9, 20),
    )
    db_session.add_all(
        [
            models.OrganizationSettings(
                organization_id=organization.id,
                school_start_date=date(2025, 9, 1),
                school_hard_end_date=date(2026, 6, 30),
            ),
            models.SchedulerSchoolYear(
                organization_id=organization.id,
                label="2025/2026",
                start_date=date(2025, 9, 1),
                hard_end_date=date(2026, 6, 30),
                is_active=True,
            ),
            timeslot,
        ]
    )
    await db_session.flush()
    course = models.Course(
        organization_id=organization.id,
        name="Curso Populado",
        abbreviation="CP",
    )
    subject = models.Subject(
        organization_id=organization.id,
        name="Disciplina Populada",
        room_type_id=normal_room_type_id,
    )
    room = models.Room(
        organization_id=organization.id,
        name="Sala Populada",
        capacity=30,
        room_type_id=normal_room_type_id,
    )
    db_session.add_all([course, subject, room])
    await db_session.flush()
    module = models.Module(
        organization_id=organization.id,
        subject_id=subject.id,
        name="Módulo Populado",
        required_minutes=60,
        order=0,
    )
    db_session.add(module)
    await db_session.flush()

    teachers = []
    classes = []
    links = []
    for index in range(12):
        teacher = await create_teacher_profile(
            db_session,
            organization_id=organization.id,
            name=f"Professor {index}",
            subject_ids=[subject.id],
        )
        teacher.availability_submitted = True
        db_session.add(
            models.Availability(
                organization_id=organization.id,
                teacher_id=teacher.id,
                timeslot_id=timeslot.id,
                score=2,
            )
        )
        school_class = models.Class(
            organization_id=organization.id,
            course_id=course.id,
            name=f"Turma {index}",
            size=20,
            grade_level=10,
            start_year=2025,
            end_year=2028,
        )
        db_session.add(school_class)
        await db_session.flush()
        teachers.append(teacher)
        classes.append(school_class)
        links.append(
            models.ClassSubjectLink(
                organization_id=organization.id,
                class_id=school_class.id,
                subject_id=subject.id,
                grade_level=10,
                teacher_id=teacher.id,
            )
        )
    db_session.add_all(links)
    await db_session.flush()
    # Readiness and prevalidation require a selected module per link.
    await db_session.execute(
        models.class_subject_module.insert(),
        [
            {
                "organization_id": organization.id,
                "class_subject_link_id": link.id,
                "module_id": module.id,
            }
            for link in links
        ],
    )
    await db_session.commit()

    async def fail_if_called(*_args, **_kwargs):
        raise AssertionError("dashboard readiness must not calculate fingerprints")

    monkeypatch.setattr(
        "app.services.scheduler_fingerprint_service.SchedulerFingerprintService.generation_input_fingerprint",
        fail_if_called,
    )

    async with TestingSessionLocal() as fresh_session:
        statements: list[str] = []
        engine = fresh_session.get_bind()

        def record(_connection, _cursor, statement, _parameters, _context, _many):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", record)
        try:
            summary = await dashboard_service.get_dashboard_summary(
                fresh_session,
                organization.id,
            )
        finally:
            event.remove(engine, "before_cursor_execute", record)

    assert summary.bases is not None
    assert summary.bases.complete is True
    assert summary.bases.depth == 6
    assert summary.prevalidation is not None
    assert summary.prevalidation.status == "READY"
    assert summary.bases.fingerprint is None
    assert summary.prevalidation.fingerprint is None
    # Room prevalidation adds three constant set queries (rooms, constraints and the
    # active school rules); the budget does not depend on the number of assignments.
    assert len(statements) <= 23


async def test_room_listing_statement_count_does_not_grow_with_home_classes(db_session):
    """R29: a lista de salas com as turmas da sala usa a mesma consulta, sem uma por sala."""
    organization = models.Organization(name="Room Listing Budget", plan_status="active")
    db_session.add(organization)
    await db_session.flush()
    await room_type_service.ensure_initial_room_types(db_session, organization.id)
    normal_type_id = await get_school_room_type_id(db_session, organization.id, "Normal")
    course = models.Course(organization_id=organization.id, name="Curso Salas", abbreviation="CSA")
    db_session.add_all(
        [
            course,
            models.Room(
                organization_id=organization.id,
                name="Sala Sem Turmas",
                capacity=30,
                room_type_id=normal_type_id,
            ),
        ]
    )
    await db_session.flush()
    organization_id = organization.id
    course_id = course.id

    async def count_listing_statements() -> int:
        db_session.expire_all()
        engine = db_session.get_bind()
        statements: list[str] = []

        def record(_connection, _cursor, statement, _parameters, _context, _many):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", record)
        try:
            await room_service.get_rooms_by_org(db_session, organization_id)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        return len(statements)

    alone = await count_listing_statements()

    for index in range(5):
        room = models.Room(
            organization_id=organization_id,
            name=f"Sala da turma {index}",
            capacity=30,
            room_type_id=normal_type_id,
        )
        db_session.add(room)
        await db_session.flush()
        for class_index in range(2):
            db_session.add(
                models.Class(
                    organization_id=organization_id,
                    name=f"Turma {index}-{class_index}",
                    size=20,
                    start_year=2025,
                    end_year=2026,
                    grade_level=10,
                    course_id=course_id,
                    home_room_id=room.id,
                )
            )
    await db_session.flush()

    with_home_classes = await count_listing_statements()

    assert alone == 1
    assert with_home_classes == alone


async def test_teacher_progress_statement_count_does_not_grow_with_classes(db_session):
    """GET /teachers/me/progress loads v1 progress once for every class of the teacher."""
    seed = await seed_generatable_school(db_session)
    teacher_id = seed.assignment.teacher_id
    organization_id = seed.organization.id
    module_minutes = seed.module.required_minutes
    await record_execution(
        db_session,
        organization_id,
        seed.year.id,
        seed.assignment.id,
        ExecutionEntry(
            "teacher-progress:lesson",
            1,
            seed.membership.id,
            "Confirmed",
            (ModuleCredit(seed.module.id, 60),),
            recorded_at=datetime(2026, 9, 22, 12, tzinfo=UTC),
        ),
        planning_relevant=False,
    )
    await db_session.commit()

    async def count_statements() -> tuple[int, list[dict]]:
        with _statement_counter(db_session) as statements:
            result = await teacher_service.get_teacher_progress(
                db_session, teacher_id, organization_id
            )
        return len(statements), result

    one_class_count, one_class_result = await count_statements()

    await add_class_sharing_subject(db_session, seed, name="B", module_minutes=100)
    await add_class_sharing_subject(db_session, seed, name="C", module_minutes=100)
    db_session.expire_all()
    three_class_count, three_class_result = await count_statements()

    assert [row["class_name"] for row in one_class_result] == ["A"]
    assert [row["class_name"] for row in three_class_result] == ["A", "B", "C"]
    assert one_class_result[0]["subjects"][0]["completed_hours"] == 1.0
    for row in three_class_result:
        module = row["subjects"][0]["modules"][0]
        assert module["hours_total"] == module_minutes / 60
        assert module["hours_completed"] == (1.0 if row["class_name"] == "A" else 0)
        assert module["hours_debt"] == 0
    assert three_class_count == one_class_count
