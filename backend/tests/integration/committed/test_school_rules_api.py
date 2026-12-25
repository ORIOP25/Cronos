"""Phase 4 S3: the school rules API, its preview and the preflight warnings.

F4-R24, F4-R27, F4-R36, F4-R47 against the real schema and tenant keys.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import delete, event, func, select

from app import models
from app.config import settings
from app.scheduler.domain.candidate import SchedulingStrategy
from app.scheduler.domain.school_rules import RuleKind
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
)
from app.scheduler.infrastructure.proposals import approve_proposal
from app.scheduler.infrastructure.queries import current_proposal
from app.scheduler.infrastructure.snapshot import load_snapshot
from app.services import school_rule_service
from app.services.preflight_service import PreflightService
from app.services.progression_service import _rule_dated_slots, get_progression
from tests._support.db_fixtures import (
    create_org_and_user,
    create_teacher_profile,
    test_engine,
)
from tests._support.scheduler_v1 import (
    MOMENT,
    add_class_sharing_subject,
    add_lesson,
    add_version,
    run_job,
    seed_generatable_school,
)
from tests.integration.committed.test_scheduler_buildings_snapshot import (
    _active_grid,
    _add_building,
    _first_building,
)

pytestmark = pytest.mark.postgresql

API = f"{settings.API_V1_STR}/school-rules"
LISBON = ZoneInfo("Europe/Lisbon")
# Far in the future, so that "future lessons" never depends on the day the test runs.
GIVEN, MONDAY, TUESDAY, LATER = (
    date(2020, 9, 7),
    date(2030, 9, 9),
    date(2030, 9, 10),
    date(2030, 10, 7),
)
TEN_DAYS = {"starts_on": "2030-09-09", "ends_on": "2030-09-18"}
LESSON = timedelta(minutes=50)


async def _school(db_session, suffix: str):
    seed = await seed_generatable_school(
        db_session,
        clerk_user_id=f"p4s3_{suffix}",
        clerk_org_id=f"p4s3_org_{suffix}",
        module_minutes=300,
    )
    seed.year.preferred_end_date = date(2031, 6, 30)
    seed.year.hard_end_date = date(2031, 7, 31)
    await db_session.commit()
    return seed, {"Authorization": f"Bearer test_p4s3_{suffix}"}


async def _teacher_name(db_session, teacher_id: int) -> str:
    return await db_session.scalar(
        select(models.OrganizationMembership.organization_display_name)
        .join(
            models.Teacher,
            models.Teacher.organization_membership_id == models.OrganizationMembership.id,
        )
        .where(models.Teacher.id == teacher_id)
    )


def _payload(*targets, kind="UNAVAILABLE", **fields):
    return {
        "kind": kind,
        "targets": [{"kind": target[0], "id": target[1]} for target in targets],
        **fields,
    }


async def _create(async_client, headers, *targets, **fields) -> dict:
    response = await async_client.post(API, headers=headers, json=_payload(*targets, **fields))
    assert response.status_code == 201, response.text
    return response.json()


async def _lesson(db_session, seed, version, day, start, *, assignment_id=None):
    begins = datetime.combine(day, start, tzinfo=LISBON).astimezone(UTC)
    return await add_lesson(
        db_session,
        seed,
        version,
        stable_key=f"{assignment_id}-{day}-{start}",
        school_date=day,
        start=begins,
        end=begins + LESSON,
        assignment_id=assignment_id,
    )


async def _lesson_rows(db_session):
    columns = SchedulerLessonV1.__table__.columns
    return (await db_session.execute(select(*columns).order_by(SchedulerLessonV1.id))).all()


async def _insert_teacher_hours(db_session, seed, minutes: int) -> models.SchoolRule:
    """Inserted directly, so that a test can use a value the API would not create."""
    rule = models.SchoolRule(
        organization_id=seed.organization.id,
        kind="TEACHER_HOURS",
        strength="HARD",
        target_count=1,
        params={"min_minutes": minutes, "max_minutes": minutes},
        targets=[
            models.SchoolRuleTarget(
                organization_id=seed.organization.id, teacher_id=seed.assignment.teacher_id
            )
        ],
    )
    db_session.add(rule)
    await db_session.commit()
    return rule


async def _rule_issues(db_session, seed):
    report = await PreflightService(db_session).evaluate(organization_id=seed.organization.id)
    issues = [issue for issue in report.issues if issue.code.startswith("RULE_")]
    return report, issues


async def test_crud_reads_each_rule_as_a_sentence_with_author_and_state(async_client, db_session):
    seed, headers = await _school(db_session, "crud")
    teacher_id = seed.assignment.teacher_id
    name = await _teacher_name(db_session, teacher_id)

    created = await _create(
        async_client,
        headers,
        ("teacher", teacher_id),
        ("class", seed.class_.id),
        start_time="09:00:00",
        end_time="10:00:00",
        **TEN_DAYS,
    )

    assert created["sentence"] == (
        f"{name} não está disponível na turma A de 09/09/2030 a 18/09/2030, das 09:00 às 10:00"
    )
    assert created["targets"] == [
        {"kind": "teacher", "id": teacher_id, "role": "INCLUDE", "name": name, "archived": False},
        {
            "kind": "class",
            "id": seed.class_.id,
            "role": "INCLUDE",
            "name": "A",
            "archived": False,
        },
    ]
    assert (created["effective_status"], created["state"]) == ("ACTIVE", "NOT_STARTED")
    membership = await db_session.get(models.OrganizationMembership, seed.membership.id)
    assert created["created_by_name"] == membership.organization_display_name
    assert created["created_at"]

    # The update keeps one target (the unique key per rule and target must not trip).
    updated = await async_client.put(
        f"{API}/{created['id']}",
        headers=headers,
        json=_payload(("teacher", teacher_id), dates=["2030-09-09"]),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["sentence"] == f"{name} não está disponível no dia 09/09/2030"
    assert updated.json()["target_count"] == 1
    assert updated.json()["created_by_name"] == created["created_by_name"]

    off = await async_client.patch(
        f"{API}/{created['id']}/status", headers=headers, json={"status": "OFF"}
    )
    assert (off.status_code, off.json()["effective_status"]) == (200, "OFF")
    listed = (await async_client.get(API, headers=headers)).json()
    assert [(row["id"], row["status"]) for row in listed] == [(created["id"], "OFF")]

    assert (await async_client.delete(f"{API}/{created['id']}", headers=headers)).status_code == 200
    assert (await async_client.get(API, headers=headers)).json() == []
    operations = await db_session.scalars(
        select(models.SchedulerStateVersionEvent.operation)
        .where(models.SchedulerStateVersionEvent.entity_type == "school_rule")
        .order_by(models.SchedulerStateVersionEvent.id)
    )
    assert list(operations) == ["CREATE", "UPDATE", "UPDATE", "DELETE"]


async def test_the_list_uses_the_same_number_of_queries_for_any_number_of_rules(
    async_client, db_session
):
    seed, headers = await _school(db_session, "queries")
    targets = (("teacher", seed.assignment.teacher_id), ("class", seed.class_.id))
    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    async def count() -> int:
        statements.clear()
        event.listen(test_engine.sync_engine, "before_cursor_execute", record)
        try:
            assert (await async_client.get(API, headers=headers)).status_code == 200
        finally:
            event.remove(test_engine.sync_engine, "before_cursor_execute", record)
        return len(statements)

    await _create(async_client, headers, *targets)
    with_one = await count()
    for _ in range(4):
        await _create(async_client, headers, *targets)
    assert await count() == with_one > 0


async def test_teacher_limit_rules_created_through_the_api_reach_the_snapshot(
    async_client, db_session
):
    seed, headers = await _school(db_session, "teacher_limits")
    teacher_id = seed.assignment.teacher_id
    teacher = ("teacher", teacher_id)
    for kind, params in (
        ("TEACHER_HOURS", {"max_minutes": 600}),
        ("TEACHER_DAYS", {"max_days": 3}),
        ("ROLE_MARGIN", {"margin_percent": 100}),
    ):
        await _create(async_client, headers, teacher, kind=kind, params=params)

    rules = (
        await load_snapshot(
            db_session,
            seed.organization.id,
            strategy=SchedulingStrategy.COMPLETE_GENERATION,
            now_utc=datetime(2030, 9, 1, tzinfo=UTC),
            school_year_id=seed.year.id,
        )
    ).snapshot.school_rules

    assert {limit.max_minutes for limit in rules.teacher_limits} == {600, None}
    assert {limit.max_days for limit in rules.teacher_limits} == {None, 3}
    assert {limit.teacher_id for limit in rules.teacher_limits} == {teacher_id}
    assert {(row.teacher_id, row.percent) for row in rules.role_margins} == {(teacher_id, 100)}


async def test_subject_window_module_hold_and_simultaneous_rules_reach_the_snapshot(
    async_client, db_session
):
    seed, headers = await _school(db_session, "subject_rules")
    subject = ("subject", seed.subject.id)
    window = await _create(
        async_client,
        headers,
        subject,
        kind="SUBJECT_WINDOW",
        start_time="14:00:00",
        end_time="18:00:00",
        weekdays=[1],
        starts_on="2030-09-09",
        ends_on="2030-09-10",
    )
    hold = await _create(
        async_client,
        headers,
        subject,
        ("module", seed.module.id),
        kind="NO_LESSONS",
        dates=["2030-09-09"],
    )
    limit = await _create(
        async_client,
        headers,
        subject,
        kind="MAX_SIMULTANEOUS",
        params={"max_teachers": 2},
        dates=["2030-09-09"],
    )

    assert (window["kind"], hold["kind"], limit["kind"]) == (
        "SUBJECT_WINDOW",
        "NO_LESSONS",
        "MAX_SIMULTANEOUS",
    )
    assert hold["sentence"] == ("Não há aulas de Subject, módulo Module no dia 09/09/2030")
    assert limit["sentence"] == (
        "No máximo 2 professores de Subject dão aulas ao mesmo tempo no dia 09/09/2030"
    )
    rules = (
        await load_snapshot(
            db_session,
            seed.organization.id,
            strategy=SchedulingStrategy.COMPLETE_GENERATION,
            now_utc=datetime(2030, 9, 1, tzinfo=UTC),
            school_year_id=seed.year.id,
        )
    ).snapshot.school_rules

    assert rules is not None
    assignment_id = seed.assignment.id
    assert {(row.assignment_id, row.module_id, row.days) for row in rules.module_holds} == {
        (assignment_id, seed.module.id, (date(2030, 9, 9),))
    }
    assert {(row.assignment_ids, row.days, row.maximum) for row in rules.simultaneous_limits} == {
        ((assignment_id,), (date(2030, 9, 9),), 2)
    }
    assert any(
        row.assignment_id == assignment_id and row.period.school_date == date(2030, 9, 10)
        for row in rules.assignment_blocks
    )

    other_subject = models.Subject(
        name="Outra",
        organization_id=seed.organization.id,
        room_type_id=seed.subject.room_type_id,
    )
    db_session.add(other_subject)
    await db_session.flush()
    other_module = models.Module(
        organization_id=seed.organization.id,
        subject_id=other_subject.id,
        name="Outro módulo",
        required_minutes=100,
        order=0,
    )
    db_session.add(other_module)
    await db_session.commit()
    wrong = await async_client.post(
        API,
        headers=headers,
        json=_payload(
            subject,
            ("module", other_module.id),
            kind="NO_LESSONS",
            dates=["2030-09-09"],
        ),
    )
    assert wrong.status_code == 422
    assert wrong.json()["detail"]["code"] == "SCHOOL_RULE_PARAM_INVALID"


async def test_room_rules_created_through_the_api_reach_the_snapshot(async_client, db_session):
    seed, headers = await _school(db_session, "room_rules")
    teacher_id = seed.assignment.teacher_id
    name = await _teacher_name(db_session, teacher_id)
    extra = models.Room(
        name="Sala Extra",
        capacity=30,
        computers=12,
        organization_id=seed.organization.id,
        room_type_id=seed.room.room_type_id,
    )
    reserved_room = models.Room(
        name="Sala Reservada",
        capacity=30,
        organization_id=seed.organization.id,
        room_type_id=seed.room.room_type_id,
    )
    other_class = models.Class(
        name="B",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=seed.course.id,
        organization_id=seed.organization.id,
    )
    db_session.add_all((extra, reserved_room, other_class))
    await db_session.flush()
    db_session.add(
        models.RoomCourse(
            organization_id=seed.organization.id,
            room_id=extra.id,
            course_id=seed.course.id,
        )
    )
    await db_session.commit()
    teacher = ("teacher", teacher_id)
    subject = ("subject", seed.subject.id)
    required = await _create(
        async_client,
        headers,
        subject,
        ("room", seed.room.id),
        kind="ROOM_REQUIRED",
    )
    preferred = await _create(
        async_client,
        headers,
        teacher,
        ("room", seed.room.id),
        ("room", extra.id),
        kind="ROOM_PREFERRED",
        strength="PREFERENCE",
        params={"room_order": [extra.id, seed.room.id]},
    )
    reserved = await _create(
        async_client,
        headers,
        ("class", other_class.id),
        ("room", reserved_room.id),
        kind="ROOM_RESERVED",
        dates=["2030-09-11"],
    )
    forbidden = await _create(
        async_client,
        headers,
        ("room", extra.id),
        kind="ROOM_FORBIDDEN",
        dates=["2030-09-12"],
    )
    exception = await _create(
        async_client,
        headers,
        teacher,
        kind="ROOM_EXCEPTION",
        params={"other_rooms": True, "without_computers": True},
        dates=["2030-09-09"],
    )

    assert required["sentence"] == ("As aulas de Subject são só na sala Sala em todos os dias")
    assert preferred["sentence"] == (
        f"As aulas com {name} preferem as salas Sala Extra e Sala em todos os dias"
    )
    assert reserved["sentence"] == (
        "A sala Sala Reservada está reservada para as aulas na turma B no dia 11/09/2030"
    )
    assert forbidden["sentence"] == ("Ninguém pode usar a sala Sala Extra no dia 12/09/2030")
    assert exception["sentence"] == (
        f"Exceção de sala com {name}: as salas obrigatórias passam a preferidas, "
        "não são precisos computadores no dia 09/09/2030"
    )
    rules = (
        await load_snapshot(
            db_session,
            seed.organization.id,
            strategy=SchedulingStrategy.COMPLETE_GENERATION,
            now_utc=datetime(2030, 9, 1, tzinfo=UTC),
            school_year_id=seed.year.id,
        )
    ).snapshot.school_rules

    assert rules is not None
    assignment_id = seed.assignment.id
    normal = rules.rooms_on(assignment_id, date(2030, 9, 10))
    assert normal.allowed == frozenset({seed.room.id})
    assert normal.preferred == (extra.id, seed.room.id)
    assert normal.course_rooms == (extra.id,)
    excepted = rules.rooms_on(assignment_id, date(2030, 9, 9))
    assert excepted.allowed is None
    assert excepted.relaxed == (seed.room.id,)
    assert excepted.preferred == (seed.room.id, extra.id)
    assert excepted.course_rooms == (extra.id,)

    invalid_preferred = await async_client.post(
        API,
        headers=headers,
        json=_payload(
            teacher,
            ("room", seed.room.id),
            kind="ROOM_PREFERRED",
            params={"room_order": [seed.room.id]},
        ),
    )
    assert invalid_preferred.status_code == 422
    assert invalid_preferred.json()["detail"]["code"] == "SCHOOL_RULE_STRENGTH_NOT_ALLOWED"
    invalid_audience = await async_client.post(
        API,
        headers=headers,
        json=_payload(("room", seed.room.id), kind="ROOM_REQUIRED"),
    )
    assert invalid_audience.status_code == 422
    assert invalid_audience.json()["detail"]["code"] == "SCHOOL_RULE_TARGET_REQUIRED"


async def test_the_preview_of_a_module_hold_releases_future_lessons_of_that_module(
    async_client, db_session
):
    seed, headers = await _school(db_session, "module_hold_preview")
    version = await add_version(db_session, seed)
    lesson = await _lesson(db_session, seed, version, MONDAY, time(9, 0))
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            module_id=seed.module.id,
            offset_minutes=0,
            minutes=50,
        )
    )
    await db_session.commit()
    body = _payload(
        ("subject", seed.subject.id),
        ("module", seed.module.id),
        kind="NO_LESSONS",
        dates=[MONDAY.isoformat()],
    )

    preview = await async_client.post(f"{API}/preview", headers=headers, json=body)

    assert preview.status_code == 200, preview.text
    assert preview.json()["affected_lessons"] == 1


async def test_unsupported_kinds_and_invalid_rules_have_stable_codes(
    async_client, db_session, monkeypatch
):
    seed, headers = await _school(db_session, "codes")
    teacher = ("teacher", seed.assignment.teacher_id)

    async def code(payload) -> tuple[int, str]:
        response = await async_client.post(API, headers=headers, json=payload)
        return response.status_code, response.json()["detail"]["code"]

    # A kind the engine does not translate is never accepted (W02).
    with monkeypatch.context() as patched:
        patched.delitem(school_rule_service.TRANSLATORS, RuleKind.ROLE_MARGIN)
        margin = _payload(teacher, kind="ROLE_MARGIN", params={"margin_percent": 100})
        assert await code(margin) == (422, "SCHOOL_RULE_KIND_NOT_SUPPORTED")
    assert await code(_payload(teacher, start_time="10:00:00", end_time="09:00:00")) == (
        422,
        "SCHOOL_RULE_TIME_RANGE_INVALID",
    )
    # A building without its own grid has no marks of its own to swap.
    await _add_building(
        db_session, seed.organization.id, name="Anexo", code="AX", has_own_grid=False
    )
    await db_session.commit()
    building = await db_session.scalar(
        select(models.SchoolBuilding).where(
            models.SchoolBuilding.organization_id == seed.organization.id,
            models.SchoolBuilding.code == "AX",
        )
    )
    swap = _payload(
        teacher,
        ("building", building.id),
        kind="SWAP_DAY",
        params={"from_date": "2030-09-09", "to_date": "2030-09-10"},
    )
    assert await code(swap) == (422, "SCHOOL_RULE_SWAP_DAY_BUILDING_WITHOUT_GRID")
    # Also on preview and on replacing a rule that exists.
    preview = await async_client.post(f"{API}/preview", headers=headers, json=swap)
    assert (preview.status_code, preview.json()["detail"]["code"]) == (
        422,
        "SCHOOL_RULE_SWAP_DAY_BUILDING_WITHOUT_GRID",
    )
    allowed = {**swap, "targets": swap["targets"][:1]}
    rule = (await async_client.post(API, headers=headers, json=allowed)).json()
    replaced = await async_client.put(f"{API}/{rule['id']}", headers=headers, json=swap)
    assert (replaced.status_code, replaced.json()["detail"]["code"]) == (
        422,
        "SCHOOL_RULE_SWAP_DAY_BUILDING_WITHOUT_GRID",
    )
    assert (await async_client.delete(f"{API}/{rule['id']}", headers=headers)).status_code == 200
    assert await db_session.scalar(select(func.count(models.SchoolRule.id))) == 0


async def test_archived_and_inactive_targets_are_refused_and_existing_rules_warn(
    async_client, db_session
):
    seed, headers = await _school(db_session, "archived")
    name = await _teacher_name(db_session, seed.assignment.teacher_id)
    rule = await _create(async_client, headers, ("class", seed.class_.id))
    seed.class_.is_archived = True
    await db_session.commit()

    refused = await async_client.post(
        API, headers=headers, json=_payload(("class", seed.class_.id))
    )
    assert refused.status_code == 404
    (listed,) = (await async_client.get(API, headers=headers)).json()
    assert listed["targets"][0]["archived"] is True
    _report, issues = await _rule_issues(db_session, seed)
    assert [(issue.code, issue.severity, issue.message) for issue in issues] == [
        (
            "RULE_TO_CONFIRM",
            "WARNING",
            "Regra sobre alguém arquivado ou inativo: «A turma A não está disponível em todos "
            "os dias».",
        )
    ]
    # The rule that already exists can still be saved with the same target.
    saved = await async_client.put(
        f"{API}/{rule['id']}", headers=headers, json=_payload(("class", seed.class_.id))
    )
    assert saved.status_code == 200, saved.text

    teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    membership = await db_session.get(
        models.OrganizationMembership, teacher.organization_membership_id
    )
    membership.lifecycle_status = models.MembershipLifecycleStatus.archived
    await db_session.commit()
    inactive = await async_client.post(
        API, headers=headers, json=_payload(("teacher", seed.assignment.teacher_id))
    )
    assert inactive.status_code == 404, name


async def test_f4_r24_creating_a_rule_changes_no_lesson_and_counts_the_future_ones(
    async_client, db_session
):
    seed, headers = await _school(db_session, "r24")
    version = await add_version(db_session, seed)
    for day in (GIVEN, MONDAY, TUESDAY, LATER):
        await _lesson(db_session, seed, version, day, time(9, 0))
    await db_session.commit()
    before = await _lesson_rows(db_session)
    body = _payload(("teacher", seed.assignment.teacher_id), ends_on="2030-09-30")

    preview = await async_client.post(f"{API}/preview", headers=headers, json=body)
    assert preview.status_code == 200, preview.text
    assert preview.json()["affected_lessons"] == 2
    assert preview.json()["conflicts"] == []
    assert await db_session.scalar(select(func.count(models.SchoolRule.id))) == 0

    # The class order preferences are never against a published lesson.
    other, _assignment, _link = await add_class_sharing_subject(
        db_session, seed, name="B", module_minutes=300
    )
    await db_session.commit()
    targets = (
        ("teacher", seed.assignment.teacher_id),
        ("class", seed.class_.id),
        ("class", other.id),
    )
    for kind, params in (
        ("BALANCE_CLASSES", {"max_difference_minutes": 60}),
        ("PRIORITY_CLASSES", {}),
    ):
        order = _payload(*targets, kind=kind, strength="PREFERENCE", params=params)
        previewed = await async_client.post(f"{API}/preview", headers=headers, json=order)
        assert previewed.status_code == 200, previewed.text
        assert previewed.json()["affected_lessons"] == 0

    created = await async_client.post(API, headers=headers, json=body)
    assert created.status_code == 201
    assert await _lesson_rows(db_session) == before

    # Editing replaces the old version of the rule in the calculation.
    edited = await async_client.post(
        f"{API}/preview",
        headers=headers,
        json={**body, "ends_on": "2030-09-09", "rule_id": created.json()["id"]},
    )
    assert edited.json()["affected_lessons"] == 1


async def test_f4_r27_another_school_never_shows_or_is_reachable(async_client, db_session):
    seed, headers = await _school(db_session, "r27_a")
    other, other_headers = await _school(db_session, "r27_b")
    foreign_teacher = ("teacher", other.assignment.teacher_id)
    mine = await _create(async_client, headers, ("teacher", seed.assignment.teacher_id))
    theirs = await _create(async_client, other_headers, foreign_teacher)

    body = _payload(foreign_teacher)
    responses = [
        await async_client.post(API, headers=headers, json=body),
        await async_client.put(f"{API}/{mine['id']}", headers=headers, json=body),
        await async_client.post(f"{API}/preview", headers=headers, json=body),
        await async_client.put(
            f"{API}/{theirs['id']}",
            headers=headers,
            json=_payload(("teacher", seed.assignment.teacher_id)),
        ),
        await async_client.patch(
            f"{API}/{theirs['id']}/status", headers=headers, json={"status": "OFF"}
        ),
        await async_client.delete(f"{API}/{theirs['id']}", headers=headers),
        await async_client.post(
            f"{API}/preview",
            headers=headers,
            json={**_payload(("teacher", seed.assignment.teacher_id)), "rule_id": theirs["id"]},
        ),
    ]
    assert [response.status_code for response in responses] == [404] * 7
    assert [row["id"] for row in (await async_client.get(API, headers=headers)).json()] == [
        mine["id"]
    ]
    assert (await async_client.get(API, headers=other_headers)).json()[0]["status"] == "ACTIVE"


async def test_a_fixed_time_lesson_is_saved_and_reaches_the_snapshot(async_client, db_session):
    seed, headers = await _school(db_session, "fixed")
    other, _other_headers = await _school(db_session, "fixed_b")
    teacher = ("teacher", seed.assignment.teacher_id)
    targets = (teacher, ("class", seed.class_.id), ("subject", seed.subject.id))
    name = await _teacher_name(db_session, seed.assignment.teacher_id)
    window = {"start_time": "09:00:00", "end_time": "10:00:00", "weekdays": [0]}
    fixed = {"kind": "FIXED_LESSON", **window}

    created = await _create(async_client, headers, *targets, **fixed)

    assert created["sentence"] == (
        f"A turma A tem Subject com {name} às segundas-feiras, das 09:00 às 10:00"
    )
    preview = await async_client.post(
        f"{API}/preview", headers=headers, json=_payload(*targets, **fixed)
    )
    assert preview.status_code == 200, preview.text
    await _rule_issues(db_session, seed)
    snapshot = (
        await load_snapshot(
            db_session,
            seed.organization.id,
            strategy=SchedulingStrategy.COMPLETE_GENERATION,
            now_utc=datetime(2030, 9, 1, tzinfo=UTC),
            school_year_id=seed.year.id,
        )
    ).snapshot
    pins = snapshot.school_rules.pins
    assert {(row.assignment_ids, row.rule_id, row.lessons) for row in pins} == {
        ((seed.assignment.id,), created["id"], 1)
    }
    assert {row.periods[0].school_date.weekday() for row in pins} == {0}
    assert {row.sentence for row in pins} == {created["sentence"]}

    async def refused(*chosen, **fields) -> tuple[int, str]:
        response = await async_client.post(
            API, headers=headers, json=_payload(*chosen, **{**fixed, **fields})
        )
        return response.status_code, response.json()["detail"]["code"]

    foreign_class = (teacher, ("class", other.class_.id))
    assert (await refused(*foreign_class))[0] == 404
    foreign_subject = (*targets[:2], ("subject", other.subject.id))
    assert (await refused(*foreign_subject))[0] == 404
    unrelated = models.Subject(
        name="Other",
        organization_id=seed.organization.id,
        room_type_id=seed.subject.room_type_id,
    )
    db_session.add(unrelated)
    await db_session.commit()
    assert await refused(*targets[:2], ("subject", unrelated.id)) == (
        422,
        "SCHOOL_RULE_ASSIGNMENT_REQUIRED",
    )
    assert await refused(*targets, start_time="10:00:00", end_time="11:00:00") == (
        422,
        "SCHOOL_RULE_NO_SLOT",
    )


async def test_switching_a_fixed_time_lesson_on_runs_its_checks_again(async_client, db_session):
    seed, headers = await _school(db_session, "fixed_on")
    teacher = ("teacher", seed.assignment.teacher_id)
    fixed = {"kind": "FIXED_LESSON", "start_time": "09:00:00", "end_time": "10:00:00"}
    rule = await _create(async_client, headers, teacher, ("class", seed.class_.id), **fixed)
    status_url = f"{API}/{rule['id']}/status"
    off = await async_client.patch(status_url, headers=headers, json={"status": "OFF"})
    assert off.status_code == 200, off.text

    other = await create_teacher_profile(db_session, organization_id=seed.organization.id)
    seed.assignment.teacher_id = other.id
    await db_session.commit()
    refused = await async_client.patch(status_url, headers=headers, json={"status": "ACTIVE"})

    assert (refused.status_code, refused.json()["detail"]["code"]) == (
        422,
        "SCHOOL_RULE_ASSIGNMENT_REQUIRED",
    )


async def test_a_fixed_time_needs_a_slot_on_the_days_of_the_rule(async_client, db_session):
    seed, headers = await _school(db_session, "fixed_days")
    await _move_tuesday_to_the_afternoon(db_session, seed)
    targets = (("teacher", seed.assignment.teacher_id), ("class", seed.class_.id))
    morning = {"kind": "FIXED_LESSON", "start_time": "09:00:00", "end_time": "10:00:00"}

    async def send(**when):
        response = await async_client.post(
            API, headers=headers, json=_payload(*targets, **morning, **when)
        )
        return response.status_code, response.json().get("detail", {}).get("code")

    refused = (422, "SCHOOL_RULE_NO_SLOT")
    assert await send(weekdays=[4]) == refused
    assert await send(weekdays=[1]) == refused
    assert await send(dates=["2031-01-03"]) == refused  # a Friday
    assert (await send(dates=["2031-01-06"]))[0] == 201  # a Monday
    assert (await send(weekdays=[0, 4]))[0] == 201


async def test_a_teacher_without_the_direction_capability_gets_403(async_client, db_session):
    seed, _headers = await _school(db_session, "perm")
    await create_org_and_user(
        db_session,
        clerk_user_id="p4s3_plain",
        email="p4s3_plain@test.pt",
        role="teacher",
        clerk_org_id="p4s3_org_perm",
    )
    await db_session.commit()
    headers = {"Authorization": "Bearer test_p4s3_plain"}
    body = _payload(("teacher", seed.assignment.teacher_id))
    responses = [
        await async_client.get(API, headers=headers),
        await async_client.post(API, headers=headers, json=body),
        await async_client.post(f"{API}/preview", headers=headers, json=body),
    ]
    assert [response.status_code for response in responses] == [403] * 3


async def test_f4_r36_a_contradiction_is_warned_with_both_sentences(async_client, db_session):
    seed, headers = await _school(db_session, "r36")
    name = await _teacher_name(db_session, seed.assignment.teacher_id)
    await _make_ready(db_session, seed)
    await _insert_teacher_hours(db_session, seed, 100)
    report_before, issues = await _rule_issues(db_session, seed)
    assert issues == []
    unavailable = (
        f"{name} não está disponível de 09/09/2030 a 18/09/2030",
        f"{name} tem exatamente 1 hora e 40 minutos por semana",
    )

    body = _payload(("teacher", seed.assignment.teacher_id), **TEN_DAYS)
    preview = (await async_client.post(f"{API}/preview", headers=headers, json=body)).json()
    (conflict,) = preview["conflicts"]
    assert (conflict["other_sentence"], conflict["sentence"]) == unavailable
    await _create(async_client, headers, ("teacher", seed.assignment.teacher_id), **TEN_DAYS)

    report, issues = await _rule_issues(db_session, seed)
    assert [(issue.code, issue.severity, issue.route, issue.message) for issue in issues] == [
        (
            "RULE_CONFLICT",
            "WARNING",
            "/school-rules",
            "Duas regras não se conseguem cumprir em conjunto: "
            f"«{unavailable[1]}» e «{unavailable[0]}».",
        )
    ]
    # Generation stays as enabled as it was without the rules.
    assert report_before.status != "BLOCKED"
    assert report.status == "READY_WITH_WARNINGS"


async def test_f4_r47_a_rule_that_lost_a_target_waits_for_confirmation(async_client, db_session):
    seed, headers = await _school(db_session, "r47")
    class_b = models.Class(
        name="B",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=seed.course.id,
        organization_id=seed.organization.id,
    )
    db_session.add(class_b)
    await db_session.commit()
    teacher = ("teacher", seed.assignment.teacher_id)
    name = await _teacher_name(db_session, seed.assignment.teacher_id)
    rule = await _create(async_client, headers, teacher, ("class", class_b.id))

    await db_session.execute(delete(models.Class).where(models.Class.id == class_b.id))
    await db_session.commit()

    sentence = (
        "Regra «não disponível» incompleta, porque se apagou um dos elementos a que se "
        f"aplicava. Resta: o professor {name}; em todos os dias. Confirme a quem se aplica"
    )
    (listed,) = (await async_client.get(API, headers=headers)).json()
    assert (listed["effective_status"], listed["sentence"]) == ("TO_CONFIRM", sentence)
    _report, issues = await _rule_issues(db_session, seed)
    assert [(issue.code, issue.message) for issue in issues] == [
        ("RULE_TO_CONFIRM", f"Regra por confirmar, não é aplicada: «{sentence}».")
    ]

    status_url = f"{API}/{rule['id']}/status"
    off = await async_client.patch(status_url, headers=headers, json={"status": "OFF"})
    assert (off.status_code, off.json()["target_count"]) == (200, 2)
    refused = await async_client.patch(status_url, headers=headers, json={"status": "ACTIVE"})
    assert (refused.status_code, refused.json()["detail"]["code"]) == (
        422,
        "SCHOOL_RULE_TARGETS_MISSING",
    )

    saved = await async_client.put(
        f"{API}/{rule['id']}", headers=headers, json=_payload(teacher, ("class", seed.class_.id))
    )
    assert (saved.json()["effective_status"], saved.json()["target_count"]) == ("ACTIVE", 2)
    assert (await _rule_issues(db_session, seed))[1] == []


@pytest.mark.parametrize(("status", "stale"), [("ACTIVE", True), ("OFF", False)])
async def test_only_a_rule_the_engine_sees_makes_the_pending_proposal_stale(
    async_client, db_session, monkeypatch, status, stale
):
    seed = await seed_generatable_school(
        db_session, clerk_user_id=f"p4s3_stale_{status}", clerk_org_id=f"p4s3_org_stale_{status}"
    )
    await db_session.commit()
    await run_job(db_session, monkeypatch, seed, key=f"stale-{status}")
    proposal = await current_proposal(db_session, seed.organization.id)
    revision = seed.state.input_revision

    await _create(
        async_client,
        {"Authorization": f"Bearer test_p4s3_stale_{status}"},
        ("teacher", seed.assignment.teacher_id),
        status=status,
    )
    await db_session.refresh(seed.state)
    assert (seed.state.input_revision != revision) is stale

    async def approve():
        return await approve_proposal(
            db_session,
            organization_id=seed.organization.id,
            proposal_id=proposal["proposal_id"],
            decided_by_membership_id=seed.membership.id,
            now_utc=MOMENT,
        )

    if stale:
        with pytest.raises(Exception, match="alterações mais recentes"):
            await approve()
    else:
        assert (await approve()).active_version_id


async def _two_buildings(db_session, suffix: str):
    """Building 1 starts at 09:00 and 10:10, building 2 at 08:30 and 09:40.

    One teacher teaches class A in building 1 and class B in building 2, and has
    marks only in building 1 (Tuesday 09:00).
    """
    seed, headers = await _school(db_session, suffix)
    organization_id = seed.organization.id
    first = await _first_building(db_session, organization_id)
    second = await _add_building(db_session, organization_id, name="Sul", code="SUL")
    grids = {}
    hours_of = {first.id: (time(9, 0), time(10, 10)), second.id: (time(8, 30), time(9, 40))}
    for building_id, hours in hours_of.items():
        grids[building_id] = await _active_grid(
            db_session,
            organization_id,
            building_id,
            [
                (weekday, start, (datetime.combine(MONDAY, start) + LESSON).time())
                for weekday in (0, 1)
                for start in hours
            ],
        )
    class_b = models.Class(
        name="B",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=seed.course.id,
        organization_id=organization_id,
        building_id=second.id,
    )
    db_session.add(class_b)
    await db_session.flush()
    assignment_b = CurricularAssignment(
        organization_id=organization_id,
        school_year_id=seed.year.id,
        class_id=class_b.id,
        subject_id=seed.subject.id,
        teacher_id=seed.assignment.teacher_id,
    )
    db_session.add(assignment_b)
    await db_session.flush()

    teacher = await db_session.get(models.Teacher, seed.assignment.teacher_id)
    teacher.availability_submitted = True
    marked = await db_session.scalar(
        select(models.Timeslot.id).where(
            models.Timeslot.grid_version_id == grids[first.id].id,
            models.Timeslot.day_of_week == 1,
            models.Timeslot.start_time == time(9, 0),
        )
    )
    db_session.add(
        models.Availability(
            organization_id=organization_id, teacher_id=teacher.id, timeslot_id=marked, score=2
        )
    )
    version = await add_version(db_session, seed)
    for start in (time(9, 0), time(10, 10)):
        await _lesson(db_session, seed, version, MONDAY, start)
    for start in (time(8, 30), time(9, 40)):
        await _lesson(db_session, seed, version, MONDAY, start, assignment_id=assignment_b.id)
    await _lesson(db_session, seed, version, TUESDAY, time(9, 0))
    await db_session.commit()
    return seed, headers, first


async def test_affected_lessons_follow_the_real_hours_of_each_building(async_client, db_session):
    seed, headers, first = await _two_buildings(db_session, "hours")
    teacher = ("teacher", seed.assignment.teacher_id)
    rule = {"dates": ["2030-09-09"], "start_time": "09:00:00", "end_time": "10:00:00"}

    async def affected(*targets, **fields) -> int:
        response = await async_client.post(
            f"{API}/preview", headers=headers, json=_payload(*targets, **fields)
        )
        assert response.status_code == 200, response.text
        return response.json()["affected_lessons"]

    # 09:00 in building 1; 08:30 and 09:40 in building 2; never 10:10.
    assert await affected(teacher, **rule) == 3
    assert await affected(teacher, ("building", first.id), **rule) == 1
    # The Tuesday lesson is lost, and on Monday only the hour marked for Tuesdays remains.
    swap = {"from_date": "2030-09-10", "to_date": "2030-09-09"}
    assert await affected(teacher, kind="SWAP_DAY", params=swap) == 1 + 3


async def test_the_preview_warns_that_the_hours_of_a_building_close_a_fixed_lesson(
    async_client, db_session
):
    seed, headers, first = await _two_buildings(db_session, "fixed_window")
    seed.class_.building_id = first.id
    await db_session.commit()
    building = ("building", first.id)
    await _create(
        async_client,
        headers,
        ("subject", seed.subject.id),
        building,
        kind="SUBJECT_WINDOW",
        start_time="09:00:00",
        end_time="10:00:00",
    )
    body = _payload(
        ("teacher", seed.assignment.teacher_id),
        ("class", seed.class_.id),
        ("subject", seed.subject.id),
        building,
        kind="FIXED_LESSON",
        start_time="10:00:00",
        end_time="12:00:00",
    )

    preview = await async_client.post(f"{API}/preview", headers=headers, json=body)

    assert preview.status_code == 200, preview.text
    assert len(preview.json()["conflicts"]) == 1


async def test_progression_capacity_takes_the_rules_into_account(async_client, db_session):
    seed, headers = await _school(db_session, "progression")
    today = date(2026, 12, 22)

    async def school_days_left() -> int:
        report = await get_progression(db_session, seed.organization.id, today=today)
        return next(
            row.school_days_left for row in report.classes if row.class_id == seed.class_.id
        )

    before = await school_days_left()
    await _create(async_client, headers, ("class", seed.class_.id), **TEN_DAYS)

    # Mondays and Tuesdays from 9 to 18 September 2030: 9, 10, 16 and 17.
    assert await school_days_left() == before - 4


async def test_turning_a_rule_off_also_makes_the_pending_proposal_stale(
    async_client, db_session, monkeypatch
):
    seed = await seed_generatable_school(
        db_session, clerk_user_id="p4s3_off", clerk_org_id="p4s3_org_off"
    )
    await db_session.commit()
    headers = {"Authorization": "Bearer test_p4s3_off"}
    rule = await _create(
        async_client, headers, ("teacher", seed.assignment.teacher_id), dates=["2030-09-09"]
    )
    # The API wrote the revision in its own session.
    await db_session.refresh(seed.state)
    await run_job(db_session, monkeypatch, seed, key="off")
    proposal = await current_proposal(db_session, seed.organization.id)
    await db_session.refresh(seed.state)
    revision = seed.state.input_revision

    response = await async_client.patch(
        f"{API}/{rule['id']}/status", headers=headers, json={"status": "OFF"}
    )

    assert response.status_code == 200, response.text
    await db_session.refresh(seed.state)
    assert seed.state.input_revision != revision
    with pytest.raises(Exception, match="alterações mais recentes"):
        await approve_proposal(
            db_session,
            organization_id=seed.organization.id,
            proposal_id=proposal["proposal_id"],
            decided_by_membership_id=seed.membership.id,
            now_utc=MOMENT,
        )


async def _make_ready(db_session, seed) -> None:
    """Everything else the preflight asks for, so that only the rules can speak."""
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            school_start_date=seed.year.start_date,
            school_hard_end_date=seed.year.hard_end_date,
        )
    )
    await db_session.execute(
        models.teacher_subject_link.insert().values(
            organization_id=seed.organization.id,
            teacher_id=seed.assignment.teacher_id,
            subject_id=seed.subject.id,
        )
    )
    await db_session.commit()


async def _move_tuesday_to_the_afternoon(db_session, seed) -> None:
    """Monday 09:00-09:50 and Tuesday 14:00-14:50."""
    slot = await db_session.scalar(
        select(models.Timeslot).where(
            models.Timeslot.organization_id == seed.organization.id,
            models.Timeslot.day_of_week == 1,
        )
    )
    slot.start_time, slot.end_time = time(14, 0), time(14, 50)
    await db_session.commit()


@pytest.mark.parametrize("case", ["weekly_minimum", "swap"])
async def test_each_weekday_has_only_its_own_hours(async_client, db_session, case):
    seed, headers = await _school(db_session, f"weekday_{case}")
    await _move_tuesday_to_the_afternoon(db_session, seed)
    teacher = ("teacher", seed.assignment.teacher_id)
    if case == "weekly_minimum":
        await _insert_teacher_hours(db_session, seed, 100)
    else:
        swap = {"from_date": TUESDAY.isoformat(), "to_date": MONDAY.isoformat()}
        await _create(async_client, headers, teacher, kind="SWAP_DAY", params=swap)
    morning = {"dates": [MONDAY.isoformat()], "start_time": "09:00:00", "end_time": "10:00:00"}

    await _create(async_client, headers, teacher, **morning)

    _report, issues = await _rule_issues(db_session, seed)
    assert [issue.code for issue in issues] == ["RULE_CONFLICT"]


async def test_editing_a_rule_replaces_its_old_version_in_the_conflicts(async_client, db_session):
    seed, headers = await _school(db_session, "replace")
    teacher = ("teacher", seed.assignment.teacher_id)
    # One of the two lesson hours of the week is enough to meet the minimum.
    await _insert_teacher_hours(db_session, seed, 50)
    rule = await _create(async_client, headers, teacher, dates=[MONDAY.isoformat()])
    moved = _payload(teacher, dates=[TUESDAY.isoformat()])

    async def conflicts(body) -> int:
        response = await async_client.post(f"{API}/preview", headers=headers, json=body)
        return len(response.json()["conflicts"])

    # A second rule would leave the week empty; the edited one replaces the first.
    assert await conflicts(moved) == 1
    assert await conflicts({**moved, "rule_id": rule["id"]}) == 0


@pytest.mark.parametrize("case", ["teacher", "no_lessons", "one_class", "swapped_marks"])
async def test_a_joint_lesson_counts_once(async_client, db_session, case):
    seed, headers = await _school(db_session, f"joint_{case}")
    class_b = models.Class(
        name="B",
        size=20,
        start_year=2026,
        end_year=2029,
        grade_level=10,
        course_id=seed.course.id,
        organization_id=seed.organization.id,
    )
    db_session.add(class_b)
    await db_session.flush()
    assignment_b = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=class_b.id,
        subject_id=seed.subject.id,
        teacher_id=seed.assignment.teacher_id,
    )
    db_session.add(assignment_b)
    await db_session.flush()
    version = await add_version(db_session, seed)
    begins = datetime.combine(MONDAY, time(9, 0), tzinfo=LISBON).astimezone(UTC)
    for assignment_id in (None, assignment_b.id):
        await add_lesson(
            db_session,
            seed,
            version,
            stable_key="joint-1",
            school_date=MONDAY,
            start=begins,
            end=begins + LESSON,
            assignment_id=assignment_id,
        )
    await db_session.commit()
    teacher = ("teacher", seed.assignment.teacher_id)
    targets, kind = {
        "teacher": ([teacher], "UNAVAILABLE"),
        "no_lessons": ([("subject", seed.subject.id)], "NO_LESSONS"),
        "one_class": ([teacher, ("class", class_b.id)], "UNAVAILABLE"),
        "swapped_marks": ([teacher], "SWAP_DAY"),
    }[case]
    params = {}
    if case == "swapped_marks":
        # No mark on Tuesday 09:00, so the marks taken to Monday refuse the lesson.
        row = await db_session.get(models.Teacher, seed.assignment.teacher_id)
        row.availability_submitted = True
        await db_session.commit()
        params = {"from_date": TUESDAY.isoformat(), "to_date": MONDAY.isoformat()}

    preview = await async_client.post(
        f"{API}/preview", headers=headers, json=_payload(*targets, kind=kind, params=params)
    )

    assert preview.json()["affected_lessons"] == 1


async def test_a_rule_for_dates_already_past_makes_the_pending_proposal_stale(
    async_client, db_session, monkeypatch
):
    # A first generation builds periods from the start of the year, past days included.
    seed = await seed_generatable_school(
        db_session, clerk_user_id="p4s3_ended", clerk_org_id="p4s3_org_ended"
    )
    await db_session.commit()
    await run_job(db_session, monkeypatch, seed, key="ended")
    proposal = await current_proposal(db_session, seed.organization.id)
    revision = seed.state.input_revision

    await _create(
        async_client,
        {"Authorization": "Bearer test_p4s3_ended"},
        ("teacher", seed.assignment.teacher_id),
        starts_on="2020-09-07",
        ends_on="2020-09-11",
    )

    await db_session.refresh(seed.state)
    assert seed.state.input_revision != revision
    with pytest.raises(Exception, match="alterações mais recentes"):
        await approve_proposal(
            db_session,
            organization_id=seed.organization.id,
            proposal_id=proposal["proposal_id"],
            decided_by_membership_id=seed.membership.id,
            now_utc=MOMENT,
        )


async def test_blocked_days_already_past_are_no_conflict_in_preview_or_preflight(
    async_client, db_session, monkeypatch
):
    seed, headers = await _school(db_session, "since")
    teacher = ("teacher", seed.assignment.teacher_id)
    await _insert_teacher_hours(db_session, seed, 100)

    async def friday(*_args):
        return date(2030, 9, 13)

    monkeypatch.setattr(school_rule_service, "school_today", friday)

    async def conflicts(body) -> tuple[int, int]:
        preview = await async_client.post(f"{API}/preview", headers=headers, json=body)
        _report, issues = await _rule_issues(db_session, seed)
        return len(preview.json()["conflicts"]), len(issues)

    past = _payload(teacher, dates=[MONDAY.isoformat()])
    rule = (await async_client.post(API, headers=headers, json=past)).json()
    assert await conflicts({**past, "rule_id": rule["id"]}) == (0, 0)

    ahead = _payload(teacher, dates=[MONDAY.isoformat(), "2030-09-16"])
    replaced = await async_client.put(f"{API}/{rule['id']}", headers=headers, json=ahead)
    assert replaced.status_code == 200, replaced.text
    assert await conflicts({**ahead, "rule_id": rule["id"]}) == (1, 1)


async def test_a_swap_in_another_building_keeps_the_marks_of_the_grid_in_use(db_session):
    seed, _headers = await _school(db_session, "swapgrid")
    organization_id = seed.organization.id
    first = await _first_building(db_session, organization_id)
    second = await _add_building(db_session, organization_id, name="Sul", code="SUL")
    teacher_id = seed.assignment.teacher_id
    monday_slot = await db_session.scalar(
        select(models.Timeslot.id).where(
            models.Timeslot.organization_id == organization_id,
            models.Timeslot.day_of_week == 0,
        )
    )

    async def dated_days(building_id: int) -> set[date]:
        await db_session.execute(delete(models.SchoolRule))
        db_session.add(
            models.SchoolRule(
                organization_id=organization_id,
                kind="SWAP_DAY",
                strength="HARD",
                target_count=2,
                params={"from_date": TUESDAY.isoformat(), "to_date": MONDAY.isoformat()},
                targets=[
                    models.SchoolRuleTarget(organization_id=organization_id, teacher_id=teacher_id),
                    models.SchoolRuleTarget(
                        organization_id=organization_id, building_id=building_id
                    ),
                ],
            )
        )
        await db_session.commit()
        _classes, teachers = await _rule_dated_slots(
            db_session,
            organization_id,
            seed.year,
            date(2026, 12, 22),
            teachers={teacher_id: None},
            links_by_class={},
            class_impossible={},
            teacher_impossible={teacher_id: frozenset({monday_slot})},
        )
        return {day for _teacher, day in teachers}

    # The day left is lost anywhere; only the grid in use takes the swapped marks.
    assert await dated_days(first.id) == {MONDAY, TUESDAY}
    assert await dated_days(second.id) == {TUESDAY}


async def test_the_preview_of_proportional_hours_shows_each_incomplete_week(
    async_client, db_session
):
    # Grid: Monday and Tuesday, 50-minute lessons. The period starts on a Tuesday.
    seed, headers = await _school(db_session, "weeks")

    async def weeks(proportional: bool) -> list[dict]:
        body = _payload(
            ("teacher", seed.assignment.teacher_id),
            kind="TEACHER_HOURS",
            params={"min_minutes": 300, "max_minutes": 300, "proportional": proportional},
            weekdays=[0, 1],
            starts_on="2030-09-10",
            ends_on="2030-09-17",
        )
        response = await async_client.post(f"{API}/preview", headers=headers, json=body)
        assert response.status_code == 200, response.text
        return response.json()["weeks"]

    assert await weeks(True) == [
        {"week_start": "2030-09-09", "school_days": 1, "min_minutes": 150, "max_minutes": 150}
    ]
    assert await weeks(False) == []


async def test_the_preview_counts_the_published_lessons_of_the_weeks_above_a_teacher_limit(
    async_client, db_session
):
    seed, headers = await _school(db_session, "over")
    version = await add_version(db_session, seed)
    # Two 50-minute lessons on two days in one week, one lesson in another week.
    for day in (GIVEN, MONDAY, TUESDAY, LATER):
        await _lesson(db_session, seed, version, day, time(9, 0))
    await db_session.commit()

    async def affected(kind: str, **params) -> int:
        body = _payload(("teacher", seed.assignment.teacher_id), kind=kind, params=params)
        response = await async_client.post(f"{API}/preview", headers=headers, json=body)
        assert response.status_code == 200, response.text
        return response.json()["affected_lessons"]

    assert await affected("TEACHER_HOURS", max_minutes=50) == 2
    assert await affected("TEACHER_HOURS", max_minutes=100) == 0
    assert await affected("TEACHER_HOURS", min_minutes=600) == 0
    assert await affected("TEACHER_DAYS", max_days=1) == 2
    assert await affected("TEACHER_DAYS", max_days=2) == 0


async def test_class_order_rules_are_previewed_and_created(async_client, db_session):
    seed, headers = await _school(db_session, "class_order")
    other, _assignment, _link = await add_class_sharing_subject(
        db_session, seed, name="Outra turma", module_minutes=300
    )
    await db_session.commit()
    teacher = ("teacher", seed.assignment.teacher_id)
    classes = (("class", seed.class_.id), ("class", other.id))

    for kind, params in (
        ("BALANCE_CLASSES", {"max_difference_minutes": 60}),
        ("PRIORITY_CLASSES", {}),
    ):
        body = _payload(teacher, *classes, kind=kind, strength="PREFERENCE", params=params)
        preview = await async_client.post(f"{API}/preview", headers=headers, json=body)
        assert preview.status_code == 200, preview.text
        assert preview.json()["affected_lessons"] == 0
        created = await async_client.post(API, headers=headers, json=body)
        assert created.status_code in (200, 201), created.text
        assert created.json()["sentence"] == preview.json()["sentence"]


async def test_a_class_order_with_another_school_is_not_found(async_client, db_session):
    seed, headers = await _school(db_session, "class_order_a")
    other, _headers = await _school(db_session, "class_order_b")
    second, _assignment, _link = await add_class_sharing_subject(
        db_session, seed, name="B", module_minutes=300
    )
    await db_session.commit()
    teacher = ("teacher", seed.assignment.teacher_id)
    classes = (("class", seed.class_.id), ("class", second.id))

    for targets in (
        (("teacher", other.assignment.teacher_id), *classes),
        (teacher, classes[0], ("class", other.class_.id)),
    ):
        for kind, params in (
            ("BALANCE_CLASSES", {"max_difference_minutes": 60}),
            ("PRIORITY_CLASSES", {}),
        ):
            body = _payload(*targets, kind=kind, strength="PREFERENCE", params=params)
            for url in (API, f"{API}/preview"):
                response = await async_client.post(url, headers=headers, json=body)
                assert response.status_code == 404, (kind, targets, response.text)


async def test_a_class_order_needs_a_teacher_of_every_class(async_client, db_session):
    seed, headers = await _school(db_session, "class_order_link")
    other, _assignment, link = await add_class_sharing_subject(
        db_session, seed, name="B", module_minutes=300
    )
    link.teacher_id = None
    idle = await create_teacher_profile(db_session, organization_id=seed.organization.id)
    await db_session.commit()
    taught = ("teacher", seed.assignment.teacher_id)
    classes = (("class", seed.class_.id), ("class", other.id))

    async def saved(kind, *targets, **params):
        body = _payload(*targets, kind=kind, strength="PREFERENCE", params=params)
        response = await async_client.post(API, headers=headers, json=body)
        return response.status_code, response.json().get("detail", {}).get("code")

    refused = (422, "SCHOOL_RULE_ASSIGNMENT_REQUIRED")
    assert await saved("BALANCE_CLASSES", taught, *classes, max_difference_minutes=60) == refused
    assert await saved("PRIORITY_CLASSES", taught, *classes) == refused
    assert await saved("PRIORITY_CLASSES", ("teacher", idle.id), classes[0]) == refused
    # One of several teachers is enough for a priority.
    both = (taught, ("teacher", idle.id), classes[0])
    assert (await saved("PRIORITY_CLASSES", *both))[0] == 201
    # The teacher of one module of the class teaches it too.
    await db_session.execute(
        models.class_subject_module.update()
        .where(models.class_subject_module.c.class_subject_link_id == link.id)
        .values(teacher_id=idle.id)
    )
    await db_session.commit()
    assert (await saved("PRIORITY_CLASSES", ("teacher", idle.id), classes[1]))[0] == 201


async def test_a_fixed_time_lesson_takes_a_place_outside_the_school(async_client, db_session):
    seed, headers = await _school(db_session, "place")
    other, _other_headers = await _school(db_session, "place_b")
    organization_id = seed.organization.id
    place = models.SchoolBuilding(
        organization_id=organization_id,
        name="Quartel",
        code="QUA",
        has_own_grid=False,
        sort_order=1,
    )
    db_session.add(place)
    await db_session.commit()
    teacher = ("teacher", seed.assignment.teacher_id)
    targets = (teacher, ("class", seed.class_.id), ("building", place.id))
    name = await _teacher_name(db_session, seed.assignment.teacher_id)
    fixed = {"kind": "FIXED_LESSON", "weekdays": [0]}
    fixed |= {"start_time": "09:00:00", "end_time": "10:00:00"}

    async def refused(*chosen) -> tuple[int, str]:
        response = await async_client.post(API, headers=headers, json=_payload(*chosen, **fixed))
        return response.status_code, response.json()["detail"]["code"]

    assert await refused(*targets) == (422, "SCHOOL_RULE_PLACE_WITHOUT_ROOM")
    foreign = await _first_building(db_session, other.organization.id)
    await db_session.commit()
    assert (await refused(*targets[:2], ("building", foreign.id)))[0] == 404

    room = models.Room(
        name="Parada",
        capacity=5,
        organization_id=organization_id,
        room_type_id=seed.room.room_type_id,
        building_id=place.id,
    )
    db_session.add(room)
    await db_session.commit()
    created = await _create(async_client, headers, *targets, **fixed)

    assert created["sentence"] == (
        f"A turma A tem aula com {name} em Quartel às segundas-feiras, das 09:00 às 10:00"
    )

    async def load(strategy=SchedulingStrategy.COMPLETE_GENERATION):
        return (
            await load_snapshot(
                db_session,
                organization_id,
                strategy=strategy,
                now_utc=datetime(2030, 9, 1, tzinfo=UTC),
                school_year_id=seed.year.id,
            )
        ).snapshot

    snapshot = await load()
    assert {row.room_ids for row in snapshot.school_rules.pins} == {(room.id,)}
    assert snapshot.shared_room_ids == {room.id}

    # The published lesson keeps the room shared after the rule is gone.
    version = await add_version(db_session, seed)
    begins = datetime.combine(MONDAY, time(9, 0), tzinfo=LISBON).astimezone(UTC)
    published = await add_lesson(
        db_session,
        seed,
        version,
        stable_key="1",
        school_date=MONDAY,
        start=begins,
        end=begins + LESSON,
    )
    published.room_id = room.id
    await db_session.commit()
    response = await async_client.delete(f"{API}/{created['id']}", headers=headers)
    assert response.status_code < 300, response.text

    updated = await load(SchedulingStrategy.ADAPTIVE_RECOVERY)
    assert updated.shared_room_ids == {room.id}


async def test_hours_that_close_every_subject_of_a_fixed_lesson_are_warned_without_one(
    async_client, db_session
):
    seed, headers = await _school(db_session, "fixed_any")
    teacher = ("teacher", seed.assignment.teacher_id)
    subject = ("subject", seed.subject.id)
    await _create(
        async_client,
        headers,
        subject,
        kind="SUBJECT_WINDOW",
        start_time="11:00:00",
        end_time="12:00:00",
    )
    body = _payload(
        teacher,
        ("class", seed.class_.id),
        kind="FIXED_LESSON",
        start_time="09:00:00",
        end_time="10:00:00",
    )

    preview = await async_client.post(f"{API}/preview", headers=headers, json=body)

    assert preview.status_code == 200, preview.text
    assert len(preview.json()["conflicts"]) == 1


async def test_a_fixed_lesson_that_lost_its_class_does_not_break_preview_or_preflight(
    async_client, db_session
):
    seed, headers = await _school(db_session, "fixed_lost")
    teacher = ("teacher", seed.assignment.teacher_id)
    await _create(
        async_client,
        headers,
        teacher,
        ("class", seed.class_.id),
        kind="FIXED_LESSON",
        start_time="09:00:00",
        end_time="10:00:00",
    )
    # What deleting the class does to the rule: its target row goes with it.
    target = models.SchoolRuleTarget
    await db_session.execute(delete(target).where(target.class_id == seed.class_.id))
    await db_session.commit()

    preview = await async_client.post(f"{API}/preview", headers=headers, json=_payload(teacher))
    _report, issues = await _rule_issues(db_session, seed)

    assert preview.status_code == 200, preview.text
    assert [issue.code for issue in issues] == ["RULE_TO_CONFIRM"]
