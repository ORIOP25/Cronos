"""Absence period API: preview and record a multi-day teacher absence (Phase 5 S5)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from joint_lesson_support import add_joint_lesson, add_joint_subject, seed_joint_pair
from pydantic import ValidationError
from sqlalchemy import event, func, select

from app import models, schemas
from app.config import settings
from app.core.exceptions import AppError
from app.scheduler.domain.serialization import payload_digest
from app.scheduler.infrastructure import absence_period
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularDebt,
    CurricularExecution,
    CurricularRequirement,
    SchedulerGroupLessonV1,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerVersionV1,
)
from app.scheduler.infrastructure.operations import record_lesson_log
from app.scheduler.infrastructure.planned_credit import settle_past_lessons
from app.scheduler.infrastructure.progress import load_executed_minutes
from tests._support.db_fixtures import create_teacher_profile
from tests._support.scheduler_v1 import add_lesson, add_version, seed_v1_assignment

pytestmark = pytest.mark.postgresql

API = settings.API_V1_STR
PREVIEW = f"{API}/occurrences/absence-period/preview"
RECORD = f"{API}/occurrences/absence-period"

MONDAY = date(2026, 9, 7)
TUESDAY = date(2026, 9, 8)
WEDNESDAY = date(2026, 9, 9)
THURSDAY = date(2026, 9, 10)
FRIDAY = date(2026, 9, 11)
NEXT_MONDAY = date(2026, 9, 14)
JOINT_DATE = date(2026, 9, 22)


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=UTC)


def _headers(clerk_user_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer test_{clerk_user_id}"}


async def _school(db_session, suffix: str, *, module_minutes: int = 1500):
    seed = await seed_v1_assignment(
        db_session,
        clerk_user_id=f"absence_{suffix}",
        clerk_org_id=f"absence_{suffix}_org",
        module_minutes=module_minutes,
    )
    seed.year.timezone = "UTC"
    await db_session.flush()
    return seed


async def _lesson(
    db_session,
    seed,
    version,
    *,
    key: str,
    day: date,
    hour: int,
    minutes: int = 60,
    assignment_id: int | None = None,
    module_id: int | None = None,
):
    start = _at(day, hour)
    lesson = await add_lesson(
        db_session,
        seed,
        version,
        stable_key=key,
        school_date=day,
        start=start,
        end=start + timedelta(minutes=minutes),
        credit_minutes=minutes,
        assignment_id=assignment_id,
    )
    db_session.add(
        SchedulerLessonSliceV1(
            organization_id=seed.organization.id,
            school_year_id=seed.year.id,
            lesson_id=lesson.id,
            module_id=module_id or seed.module.id,
            offset_minutes=0,
            minutes=minutes,
        )
    )
    await db_session.flush()
    return lesson


async def _timeslot(db_session, seed, day: date, hour: int, minutes: int = 60) -> None:
    db_session.add(
        models.Timeslot(
            organization_id=seed.organization.id,
            day_of_week=day.weekday(),
            start_time=time(hour),
            end_time=(datetime.combine(day, time(hour)) + timedelta(minutes=minutes)).time(),
        )
    )
    await db_session.flush()


async def _count(db_session, model, *conditions) -> int:
    return await db_session.scalar(select(func.count()).select_from(model).where(*conditions))


async def _state_revisions(db_session, state_id: int) -> tuple[int, int]:
    row = (
        await db_session.execute(
            select(
                models.SchedulerSchoolYearState.input_revision,
                models.SchedulerSchoolYearState.planning_revision,
            ).where(models.SchedulerSchoolYearState.id == state_id)
        )
    ).one()
    return int(row[0]), int(row[1])


async def _log_rows(db_session, organization_id: int) -> list[SchedulerLessonLogV1]:
    return list(
        (
            await db_session.scalars(
                select(SchedulerLessonLogV1)
                .where(SchedulerLessonLogV1.organization_id == organization_id)
                .order_by(SchedulerLessonLogV1.id)
                .execution_options(populate_existing=True)
            )
        ).all()
    )


def _body(seed, *, date_from: date, date_to: date, **extra) -> dict:
    return {
        "teacher_id": seed.assignment.teacher_id,
        "date_from": date_from.isoformat(),
        "date_to": date_to.isoformat(),
        **extra,
    }


async def _five_day_school(db_session, suffix: str, *, with_substitute: bool = False):
    seed = await _school(db_session, suffix)
    if with_substitute:
        seed = await _add_substitute(db_session, seed, name="Substituto")
        for day in (MONDAY, TUESDAY, WEDNESDAY, THURSDAY, FRIDAY):
            for hour in (9, 10, 11):
                await _timeslot(db_session, seed, day, hour)
    version = await add_version(db_session, seed, status="ACTIVE")
    slots = [
        (MONDAY, 9),
        (MONDAY, 10),
        (TUESDAY, 9),
        (TUESDAY, 10),
        (WEDNESDAY, 9),
        (WEDNESDAY, 10),
        (THURSDAY, 9),
        (THURSDAY, 10),
        (FRIDAY, 9),
        (FRIDAY, 10),
        (FRIDAY, 11),
    ]
    lessons = [
        await _lesson(
            db_session,
            seed,
            version,
            key=f"five-{index}",
            day=day,
            hour=hour,
        )
        for index, (day, hour) in enumerate(slots)
    ]
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lessons[0].id,
        status="OCCURRENCE",
        summary="Falta já registada.",
        notes=None,
        now_utc=_at(MONDAY, 9),
        planning_relevant=True,
    )
    await db_session.commit()
    return seed, version, lessons


async def _add_substitute(db_session, seed, *, name: str, module_minutes: int = 1500):
    subject = models.Subject(
        name=f"Sub {name}",
        organization_id=seed.organization.id,
        room_type_id=seed.subject.room_type_id,
    )
    db_session.add(subject)
    await db_session.flush()
    module = models.Module(
        organization_id=seed.organization.id,
        subject_id=subject.id,
        name=f"Modulo {name}",
        required_minutes=module_minutes,
        order=1,
    )
    db_session.add(module)
    await db_session.flush()
    teacher = await create_teacher_profile(
        db_session,
        organization_id=seed.organization.id,
        name=name,
        subject_ids=[subject.id],
    )
    assignment = CurricularAssignment(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        class_id=seed.class_.id,
        subject_id=subject.id,
        teacher_id=teacher.id,
    )
    db_session.add(assignment)
    await db_session.flush()
    db_session.add(
        CurricularRequirement(
            organization_id=seed.organization.id,
            assignment_id=assignment.id,
            module_id=module.id,
            sequence=1,
            required_minutes=module_minutes,
        )
    )
    await db_session.flush()
    return SimpleNamespace(
        seed=seed,
        subject=subject,
        module=module,
        teacher=teacher,
        assignment=assignment,
    )


async def test_f5_r01_five_day_absence_previews_then_records_only_the_new_lessons(
    async_client: AsyncClient, db_session
):
    seed, _version, lessons = await _five_day_school(db_session, "r01")
    headers = _headers("absence_r01")
    body = _body(seed, date_from=MONDAY, date_to=FRIDAY)

    preview = await async_client.post(PREVIEW, json=body, headers=headers)
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert data["teacher_id"] == seed.assignment.teacher_id
    assert data["teacher_name"] == "Prof. Teste"
    assert data["class_days"] == 5
    assert data["suggest_dated_rule"] is False
    assert len(data["lessons"]) == 11
    assert [card["state"] for card in data["lessons"]].count("NEW") == 10
    assert data["kept"] == 1
    assert (data["substituted"], data["gaps"], data["pending"], data["kept"]) == (0, 10, 0, 1)
    assert len(data["fingerprint"]) == 64

    old_log = (
        await db_session.scalars(
            select(SchedulerLessonLogV1)
            .where(SchedulerLessonLogV1.organization_id == seed.organization.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    assert len(old_log) == 1
    old_revision = old_log[0].revision

    record = await async_client.post(
        RECORD, json={**body, "fingerprint": data["fingerprint"]}, headers=headers
    )
    assert record.status_code == 200, record.text
    recorded = record.json()
    assert recorded["fingerprint"] == data["fingerprint"]
    for field in ("substituted", "gaps", "pending", "kept", "class_days"):
        assert recorded[field] == data[field]

    logs = await _log_rows(db_session, seed.organization.id)
    assert len(logs) == 11
    old_kept = next(row for row in logs if row.lesson_id == lessons[0].id)
    assert (old_kept.revision, old_kept.status, old_kept.decision) == (
        old_revision,
        "OCCURRENCE",
        None,
    )
    new_logs = [row for row in logs if row.lesson_id != lessons[0].id]
    assert {row.status for row in new_logs} == {"OCCURRENCE"}
    assert {row.decision for row in new_logs} == {"GAP"}


async def test_f5_r02_error_on_the_eighth_lesson_leaves_nothing_saved(
    async_client: AsyncClient, db_session, monkeypatch
):
    seed, _version, _lessons = await _five_day_school(db_session, "r02")
    headers = _headers("absence_r02")
    body = _body(seed, date_from=MONDAY, date_to=FRIDAY)

    preview = await async_client.post(PREVIEW, json=body, headers=headers)
    assert preview.status_code == 200, preview.text
    fingerprint = preview.json()["fingerprint"]

    original = occurrences_v1.decide_occurrence
    calls = {"count": 0}

    async def failing_decision(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 8:
            raise RuntimeError("falha forçada na oitava aula")
        return await original(*args, **kwargs)

    monkeypatch.setattr(occurrences_v1, "decide_occurrence", failing_decision)
    before_revisions = await _state_revisions(db_session, seed.state.id)

    with pytest.raises(RuntimeError, match="falha forçada na oitava aula"):
        await async_client.post(RECORD, json={**body, "fingerprint": fingerprint}, headers=headers)
    assert calls["count"] == 8

    assert (
        await _count(
            db_session,
            SchedulerLessonLogV1,
            SchedulerLessonLogV1.organization_id == seed.organization.id,
        )
        == 1
    )
    assert (
        await _count(
            db_session,
            CurricularDebt,
            CurricularDebt.organization_id == seed.organization.id,
        )
        == 0
    )
    assert (
        await _count(
            db_session,
            models.OperationalScheduleBlock,
            models.OperationalScheduleBlock.organization_id == seed.organization.id,
        )
        == 0
    )
    assert await _state_revisions(db_session, seed.state.id) == before_revisions


async def test_f5_r03_joint_lesson_absence_is_one_card_and_both_classes_match(
    async_client: AsyncClient, db_session
):
    seed, _class_b, assignment_b, _group = await seed_joint_pair(
        db_session, clerk_user_id="absence_r03", clerk_org_id="absence_r03_org"
    )
    seed.year.timezone = "UTC"
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson_a, lesson_b = await add_joint_lesson(
        db_session,
        seed,
        assignment_b,
        version,
        stable_key="absence-joint",
        school_date=JOINT_DATE,
        start=_at(JOINT_DATE, 10),
        minutes=60,
    )
    await db_session.commit()
    headers = _headers("absence_r03")
    body = _body(seed, date_from=JOINT_DATE, date_to=JOINT_DATE, without_choice="GAP")

    preview = await async_client.post(PREVIEW, json=body, headers=headers)
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert len(data["lessons"]) == 1
    card = data["lessons"][0]
    assert card["lesson_id"] == min(lesson_a.id, lesson_b.id)
    assert card["state"] == "NEW"
    assert card["classes"] == [
        {"id": seed.class_.id, "name": "A"},
        {"id": _class_b.id, "name": "B"},
    ]
    assert (data["gaps"], data["kept"]) == (1, 0)

    record = await async_client.post(
        RECORD, json={**body, "fingerprint": data["fingerprint"]}, headers=headers
    )
    assert record.status_code == 200, record.text
    assert record.json()["gaps"] == 1

    logs = await _log_rows(db_session, seed.organization.id)
    assert {row.lesson_id for row in logs} == {lesson_a.id, lesson_b.id}
    assert {row.decision for row in logs} == {"GAP"}
    assert {row.status for row in logs} == {"OCCURRENCE"}


async def test_a_joint_lesson_takes_one_substitute_for_both_classes(
    async_client: AsyncClient, db_session
):
    seed, class_b, assignment_b, _group = await seed_joint_pair(
        db_session, clerk_user_id="absence_joint_sub", clerk_org_id="absence_joint_sub_org"
    )
    seed.year.timezone = "UTC"
    version = await add_version(db_session, seed, status="ACTIVE")
    await add_joint_lesson(
        db_session,
        seed,
        assignment_b,
        version,
        stable_key="absence-joint-sub",
        school_date=JOINT_DATE,
        start=_at(JOINT_DATE, 10),
        minutes=60,
    )
    await _timeslot(db_session, seed, JOINT_DATE, 10)
    subject, teacher, _module, _assignments = await add_joint_subject(
        db_session, seed, class_b, name="Inglês"
    )
    await db_session.commit()
    headers = _headers("absence_joint_sub")
    body = _body(seed, date_from=JOINT_DATE, date_to=JOINT_DATE)

    preview = await async_client.post(PREVIEW, json=body, headers=headers)
    assert preview.status_code == 200, preview.text
    data = preview.json()
    card = data["lessons"][0]
    assert (data["substituted"], card["substitute_teacher_id"], card["substitute_subject_id"]) == (
        1,
        teacher.id,
        subject.id,
    )
    record = await async_client.post(
        RECORD, json={**body, "fingerprint": data["fingerprint"]}, headers=headers
    )
    assert record.status_code == 200, record.text

    blocks = (
        await db_session.scalars(
            select(models.OperationalScheduleBlock).where(
                models.OperationalScheduleBlock.organization_id == seed.organization.id
            )
        )
    ).all()
    assert {(row.class_id, row.teacher_id, row.subject_id) for row in blocks} == {
        (seed.class_.id, teacher.id, subject.id),
        (class_b.id, teacher.id, subject.id),
    }
    logs = await _log_rows(db_session, seed.organization.id)
    assert [row.decision for row in logs] == ["SUBSTITUTED", "SUBSTITUTED"]


async def test_a_lesson_outside_the_grid_has_no_substitute_and_keeps_the_period(
    async_client: AsyncClient, db_session
):
    seed = await _school(db_session, "off_grid")
    version = await add_version(db_session, seed, status="ACTIVE")
    await _lesson(db_session, seed, version, key="off-grid", day=MONDAY, hour=10)
    await _timeslot(db_session, seed, MONDAY, 11)
    await _add_substitute(db_session, seed, name="Livre")
    await db_session.commit()

    preview = await async_client.post(
        PREVIEW,
        json=_body(seed, date_from=MONDAY, date_to=MONDAY),
        headers=_headers("absence_off_grid"),
    )
    assert preview.status_code == 200, preview.text
    card = preview.json()["lessons"][0]
    assert (card["state"], card["decision"], card["candidates"]) == ("NEW", "GAP", [])


async def test_f5_r37_automatic_credit_is_reverted_once_and_given_lesson_kept(
    async_client: AsyncClient, db_session
):
    seed = await _school(db_session, "r37")
    db_session.add(
        models.OrganizationSettings(
            organization_id=seed.organization.id,
            lesson_logs_enabled=False,
            lesson_approval_enabled=False,
        )
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    automatic = await _lesson(db_session, seed, version, key="auto", day=JOINT_DATE, hour=9)
    given = await _lesson(db_session, seed, version, key="given", day=JOINT_DATE, hour=10)
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=given.id,
        status="COMPLETED",
        summary="Aula dada por uma pessoa.",
        notes=None,
        now_utc=given.ends_at,
        planning_relevant=True,
    )
    await db_session.commit()
    settled = await settle_past_lessons(
        db_session, seed.organization.id, seed.year, given.ends_at + timedelta(minutes=5)
    )
    await db_session.commit()
    assert (settled.lessons, settled.minutes) == (1, 60)

    executed_before = await load_executed_minutes(
        db_session, seed.organization.id, [seed.assignment.id]
    )
    assert sum(executed_before[seed.assignment.id].values()) == 120
    logs_before = {row.lesson_id: row for row in await _log_rows(db_session, seed.organization.id)}
    automatic_before = logs_before[automatic.id]
    given_before = logs_before[given.id]
    assert (automatic_before.status, automatic_before.counted_automatically) == (
        "COMPLETED",
        True,
    )
    assert (given_before.status, given_before.counted_automatically) == ("COMPLETED", False)
    given_revision = given_before.revision

    headers = _headers("absence_r37")
    body = _body(seed, date_from=JOINT_DATE, date_to=JOINT_DATE, without_choice="GAP")
    preview = await async_client.post(PREVIEW, json=body, headers=headers)
    assert preview.status_code == 200, preview.text
    cards = {card["start_time"]: card for card in preview.json()["lessons"]}
    assert cards["09:00:00"]["state"] == "NEW"
    assert cards["10:00:00"]["state"] == "KEPT_GIVEN"
    assert preview.json()["kept"] == 1

    executed_after_preview = await load_executed_minutes(
        db_session, seed.organization.id, [seed.assignment.id]
    )
    assert sum(executed_after_preview[seed.assignment.id].values()) == 120

    record = await async_client.post(
        RECORD,
        json={**body, "fingerprint": preview.json()["fingerprint"]},
        headers=headers,
    )
    assert record.status_code == 200, record.text
    assert record.json()["kept"] == 1

    executed_after = await load_executed_minutes(
        db_session, seed.organization.id, [seed.assignment.id]
    )
    assert sum(executed_after[seed.assignment.id].values()) == 60
    logs_after = {row.lesson_id: row for row in await _log_rows(db_session, seed.organization.id)}
    automatic_after = logs_after[automatic.id]
    given_after = logs_after[given.id]
    assert (automatic_after.status, automatic_after.decision) == ("OCCURRENCE", "GAP")
    assert automatic_after.counted_automatically is False
    assert (given_after.status, given_after.revision) == ("COMPLETED", given_revision)
    reversals = await _count(
        db_session,
        CurricularExecution,
        CurricularExecution.organization_id == seed.organization.id,
        CurricularExecution.assignment_id == seed.assignment.id,
        CurricularExecution.reversal_of_id.is_not(None),
    )
    assert reversals == 1


async def test_f5_r38_group_lesson_is_a_card_without_record(async_client: AsyncClient, db_session):
    seed = await _school(db_session, "r38")
    version = await add_version(db_session, seed, status="ACTIVE")
    normal = await _lesson(db_session, seed, version, key="normal", day=JOINT_DATE, hour=9)
    group_day = JOINT_DATE + timedelta(days=1)
    group = models.StudentGroup(
        organization_id=seed.organization.id,
        name="Nível de grupo",
        teacher_id=seed.assignment.teacher_id,
        room_id=seed.room.id,
        weekly_minutes=60,
        lessons_per_day=1,
        starts_on=group_day,
        ends_on=group_day,
        class_count=1,
        classes=[
            models.StudentGroupClass(
                organization_id=seed.organization.id,
                class_id=seed.class_.id,
                student_count=5,
                linked=False,
            )
        ],
    )
    db_session.add(group)
    await db_session.flush()
    group_lesson = SchedulerGroupLessonV1(
        organization_id=seed.organization.id,
        school_year_id=seed.year.id,
        version_id=version.id,
        group_id=group.id,
        stable_key="group-absence",
        teacher_id=seed.assignment.teacher_id,
        room_id=seed.room.id,
        starts_at=_at(group_day, 10),
        ends_at=_at(group_day, 11),
    )
    db_session.add(group_lesson)
    await db_session.commit()

    headers = _headers("absence_r38")
    body = _body(seed, date_from=JOINT_DATE, date_to=group_day)
    preview = await async_client.post(PREVIEW, json=body, headers=headers)
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert len(data["lessons"]) == 2
    by_state = {card["state"]: card for card in data["lessons"]}
    assert set(by_state) == {"NEW", "GROUP"}
    group_card = by_state["GROUP"]
    assert group_card["lesson_id"] == group_lesson.id
    assert group_card["decision"] is None
    assert group_card["candidates"] == []
    assert group_card["subject_name"] == "Nível de grupo"
    assert group_card["classes"] == [{"id": seed.class_.id, "name": "A"}]
    assert data["class_days"] == 1
    assert (data["gaps"], data["kept"]) == (1, 0)

    record = await async_client.post(
        RECORD, json={**body, "fingerprint": data["fingerprint"]}, headers=headers
    )
    assert record.status_code == 200, record.text
    assert {card["state"] for card in record.json()["lessons"]} == {"NEW", "GROUP"}

    logs = await _log_rows(db_session, seed.organization.id)
    assert [row.lesson_id for row in logs] == [normal.id]


async def test_f5_r39_a_substitute_used_once_is_no_longer_a_candidate(
    async_client: AsyncClient, db_session
):
    seed = await _school(db_session, "r39")
    substitute = await _add_substitute(db_session, seed, name="Substituto")
    rule = models.SchoolRule(
        organization_id=seed.organization.id,
        kind="TEACHER_HOURS",
        strength="HARD",
        target_count=1,
        params={"min_minutes": 0, "max_minutes": 120},
        targets=[
            models.SchoolRuleTarget(
                organization_id=seed.organization.id,
                teacher_id=substitute.teacher.id,
            )
        ],
    )
    db_session.add(rule)
    await db_session.flush()
    for day in (MONDAY, TUESDAY, WEDNESDAY):
        await _timeslot(db_session, seed, day, 11)
    version = await add_version(db_session, seed, status="ACTIVE")
    first = await _lesson(db_session, seed, version, key="absence-tue", day=TUESDAY, hour=11)
    second = await _lesson(db_session, seed, version, key="absence-wed", day=WEDNESDAY, hour=11)
    await _lesson(
        db_session,
        seed,
        version,
        key="substitute-own",
        day=MONDAY,
        hour=11,
        assignment_id=substitute.assignment.id,
        module_id=substitute.module.id,
    )
    await db_session.commit()

    headers = _headers("absence_r39")
    body = _body(seed, date_from=TUESDAY, date_to=WEDNESDAY)
    preview = await async_client.post(PREVIEW, json=body, headers=headers)
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert [card["lesson_id"] for card in data["lessons"]] == [first.id, second.id]
    first_card, second_card = data["lessons"]
    assert [row["teacher_id"] for row in first_card["candidates"]] == [substitute.teacher.id]
    assert first_card["decision"] == "SUBSTITUTED"
    assert first_card["substitute_teacher_id"] == substitute.teacher.id
    assert first_card["substitute_subject_id"] == substitute.subject.id
    assert second_card["candidates"] == []
    assert second_card["decision"] == "GAP"
    assert (data["substituted"], data["gaps"]) == (1, 1)

    record = await async_client.post(
        RECORD, json={**body, "fingerprint": data["fingerprint"]}, headers=headers
    )
    assert record.status_code == 200, record.text
    assert (record.json()["substituted"], record.json()["gaps"]) == (1, 1)

    logs = {row.lesson_id: row for row in await _log_rows(db_session, seed.organization.id)}
    assert logs[first.id].decision == "SUBSTITUTED"
    assert logs[second.id].decision == "GAP"
    blocks = (
        await db_session.scalars(
            select(models.OperationalScheduleBlock).where(
                models.OperationalScheduleBlock.organization_id == seed.organization.id,
                models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
            )
        )
    ).all()
    assert [(row.teacher_id, row.source_v1_lesson_log_id) for row in blocks] == [
        (substitute.teacher.id, logs[first.id].id)
    ]


async def test_planned_substitutions_use_up_the_hours_of_the_substitute_subject(
    async_client: AsyncClient, db_session
):
    """Two hours left in one module and one in the next: three lessons, never a fourth."""
    seed = await _school(db_session, "used_up")
    substitute = await _add_substitute(db_session, seed, name="Substituto", module_minutes=120)
    following = models.Module(
        organization_id=seed.organization.id,
        subject_id=substitute.subject.id,
        name="Modulo seguinte",
        required_minutes=60,
        order=2,
    )
    db_session.add(following)
    await db_session.flush()
    db_session.add(
        CurricularRequirement(
            organization_id=seed.organization.id,
            assignment_id=substitute.assignment.id,
            module_id=following.id,
            sequence=2,
            required_minutes=60,
        )
    )
    version = await add_version(db_session, seed, status="ACTIVE")
    days = (TUESDAY, WEDNESDAY, THURSDAY, FRIDAY)
    for day in days:
        await _timeslot(db_session, seed, day, 11)
        await _lesson(db_session, seed, version, key=f"used-{day}", day=day, hour=11)
    await db_session.commit()

    headers = _headers("absence_used_up")
    # Two absences, one after the other: the second one counts what the first one planned.
    decisions = []
    for first, last in ((TUESDAY, WEDNESDAY), (THURSDAY, FRIDAY)):
        body = _body(seed, date_from=first, date_to=last)
        preview = await async_client.post(PREVIEW, json=body, headers=headers)
        assert preview.status_code == 200, preview.text
        body["fingerprint"] = preview.json()["fingerprint"]
        record = await async_client.post(RECORD, json=body, headers=headers)
        assert record.status_code == 200, record.text
        decisions += [card["decision"] for card in record.json()["lessons"]]

    assert decisions == ["SUBSTITUTED", "SUBSTITUTED", "SUBSTITUTED", "GAP"]
    modules = await db_session.scalars(
        select(models.OperationalScheduleBlock.module_id)
        .where(
            models.OperationalScheduleBlock.organization_id == seed.organization.id,
            models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
        )
        .order_by(models.OperationalScheduleBlock.date)
    )
    assert list(modules) == [substitute.module.id, substitute.module.id, following.id]


async def test_preview_saves_nothing_and_a_change_between_calls_conflicts(
    async_client: AsyncClient, db_session
):
    seed = await _school(db_session, "preview")
    version = await add_version(db_session, seed, status="ACTIVE")
    await _lesson(db_session, seed, version, key="preview-1", day=MONDAY, hour=9)
    second = await _lesson(db_session, seed, version, key="preview-2", day=TUESDAY, hour=9)
    await db_session.commit()
    headers = _headers("absence_preview")
    body = _body(seed, date_from=MONDAY, date_to=TUESDAY)

    before = (
        await _count(
            db_session,
            SchedulerLessonLogV1,
            SchedulerLessonLogV1.organization_id == seed.organization.id,
        ),
        await _count(
            db_session,
            CurricularDebt,
            CurricularDebt.organization_id == seed.organization.id,
        ),
        await _count(
            db_session,
            models.OperationalScheduleBlock,
            models.OperationalScheduleBlock.organization_id == seed.organization.id,
        ),
        await _state_revisions(db_session, seed.state.id),
    )

    first_preview = await async_client.post(PREVIEW, json=body, headers=headers)
    assert first_preview.status_code == 200, first_preview.text
    second_preview = await async_client.post(PREVIEW, json=body, headers=headers)
    assert second_preview.status_code == 200, second_preview.text
    assert first_preview.json() == second_preview.json()
    preview_payload = first_preview.json()
    fingerprint = preview_payload["fingerprint"]
    without_fingerprint = {
        key: value for key, value in preview_payload.items() if key != "fingerprint"
    }
    assert payload_digest(without_fingerprint) == fingerprint

    after_preview = (
        await _count(
            db_session,
            SchedulerLessonLogV1,
            SchedulerLessonLogV1.organization_id == seed.organization.id,
        ),
        await _count(
            db_session,
            CurricularDebt,
            CurricularDebt.organization_id == seed.organization.id,
        ),
        await _count(
            db_session,
            models.OperationalScheduleBlock,
            models.OperationalScheduleBlock.organization_id == seed.organization.id,
        ),
        await _state_revisions(db_session, seed.state.id),
    )
    assert after_preview == before

    # A change in between invalidates the preview fingerprint.
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=second.id,
        status="OCCURRENCE",
        summary="Outra falta entretanto.",
        notes=None,
        now_utc=_at(TUESDAY, 9),
        planning_relevant=True,
    )
    await db_session.commit()
    counts_before_conflict = (
        await _count(
            db_session,
            SchedulerLessonLogV1,
            SchedulerLessonLogV1.organization_id == seed.organization.id,
        ),
        await _count(
            db_session,
            CurricularDebt,
            CurricularDebt.organization_id == seed.organization.id,
        ),
        await _count(
            db_session,
            models.OperationalScheduleBlock,
            models.OperationalScheduleBlock.organization_id == seed.organization.id,
        ),
    )

    conflict = await async_client.post(
        RECORD, json={**body, "fingerprint": fingerprint}, headers=headers
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["detail"]["code"] == "absence_period_changed"
    counts_after_conflict = (
        await _count(
            db_session,
            SchedulerLessonLogV1,
            SchedulerLessonLogV1.organization_id == seed.organization.id,
        ),
        await _count(
            db_session,
            CurricularDebt,
            CurricularDebt.organization_id == seed.organization.id,
        ),
        await _count(
            db_session,
            models.OperationalScheduleBlock,
            models.OperationalScheduleBlock.organization_id == seed.organization.id,
        ),
    )
    assert counts_after_conflict == counts_before_conflict


async def test_without_choice_gap_and_one_explicit_pending_choice(
    async_client: AsyncClient, db_session
):
    seed = await _school(db_session, "gap")
    version = await add_version(db_session, seed, status="ACTIVE")
    first = await _lesson(db_session, seed, version, key="gap-1", day=MONDAY, hour=9)
    second = await _lesson(db_session, seed, version, key="gap-2", day=TUESDAY, hour=9)
    await db_session.commit()
    headers = _headers("absence_gap")
    body = _body(
        seed,
        date_from=MONDAY,
        date_to=TUESDAY,
        without_choice="GAP",
        choices=[{"lesson_id": second.id, "decision": "PENDING"}],
    )

    preview = await async_client.post(PREVIEW, json=body, headers=headers)
    assert preview.status_code == 200, preview.text
    data = preview.json()
    decisions = {card["lesson_id"]: card["decision"] for card in data["lessons"]}
    assert decisions == {first.id: "GAP", second.id: "PENDING"}
    assert (data["gaps"], data["pending"]) == (1, 1)

    record = await async_client.post(
        RECORD, json={**body, "fingerprint": data["fingerprint"]}, headers=headers
    )
    assert record.status_code == 200, record.text
    logs = {row.lesson_id: row for row in await _log_rows(db_session, seed.organization.id)}
    assert logs[first.id].decision == "GAP"
    assert (logs[second.id].status, logs[second.id].decision) == ("OCCURRENCE", None)
    assert (
        await _count(
            db_session,
            CurricularDebt,
            CurricularDebt.organization_id == seed.organization.id,
        )
        == 1
    )


async def test_a_refused_substitute_choice_is_flagged_then_conflicts_on_record(
    async_client: AsyncClient, db_session
):
    seed = await _school(db_session, "refused")
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson = await _lesson(db_session, seed, version, key="refused-1", day=MONDAY, hour=9)
    await db_session.commit()
    headers = _headers("absence_refused")
    body = _body(
        seed,
        date_from=MONDAY,
        date_to=MONDAY,
        choices=[
            {
                "lesson_id": lesson.id,
                "decision": "SUBSTITUTED",
                "substitute_teacher_id": 999_991,
                "substitute_subject_id": 999_992,
            }
        ],
    )

    preview = await async_client.post(PREVIEW, json=body, headers=headers)
    assert preview.status_code == 200, preview.text
    card = preview.json()["lessons"][0]
    assert card["choice_refused"] is True
    assert card["decision"] == "GAP"
    assert card["substitute_teacher_id"] is None

    record = await async_client.post(
        RECORD,
        json={**body, "fingerprint": preview.json()["fingerprint"]},
        headers=headers,
    )
    assert record.status_code == 409, record.text
    assert record.json()["detail"]["code"] == "absence_period_changed"
    assert (
        await _count(
            db_session,
            SchedulerLessonLogV1,
            SchedulerLessonLogV1.organization_id == seed.organization.id,
        )
        == 0
    )


async def test_a_choice_for_a_lesson_that_is_not_new_is_a_conflict(
    async_client: AsyncClient, db_session
):
    seed = await _school(db_session, "stale")
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson = await _lesson(db_session, seed, version, key="stale-1", day=MONDAY, hour=9)
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status="OCCURRENCE",
        summary="Já registada.",
        notes=None,
        now_utc=_at(MONDAY, 9),
        planning_relevant=True,
    )
    await db_session.commit()
    headers = _headers("absence_stale")
    body = _body(
        seed,
        date_from=MONDAY,
        date_to=MONDAY,
        choices=[{"lesson_id": lesson.id, "decision": "GAP"}],
    )

    preview = await async_client.post(PREVIEW, json=body, headers=headers)
    assert preview.status_code == 409, preview.text
    assert preview.json()["detail"]["code"] == "absence_period_changed"

    missing = _body(
        seed,
        date_from=MONDAY,
        date_to=MONDAY,
        choices=[{"lesson_id": 999_999, "decision": "GAP"}],
    )
    missing_preview = await async_client.post(PREVIEW, json=missing, headers=headers)
    assert missing_preview.status_code == 409, missing_preview.text


async def test_hours_limit_only_the_first_and_last_day_lessons(
    async_client: AsyncClient, db_session
):
    seed = await _school(db_session, "hours")
    version = await add_version(db_session, seed, status="ACTIVE")
    monday_early = await _lesson(db_session, seed, version, key="h-mon-9", day=MONDAY, hour=9)
    monday_late = await _lesson(db_session, seed, version, key="h-mon-11", day=MONDAY, hour=11)
    tuesday_early = await _lesson(db_session, seed, version, key="h-tue-9", day=TUESDAY, hour=9)
    tuesday_late = await _lesson(db_session, seed, version, key="h-tue-10", day=TUESDAY, hour=10)
    await db_session.commit()
    headers = _headers("absence_hours")
    body = _body(
        seed,
        date_from=MONDAY,
        date_to=TUESDAY,
        start_time="11:00",
        end_time="10:00",
    )

    preview = await async_client.post(PREVIEW, json=body, headers=headers)
    assert preview.status_code == 200, preview.text
    assert [card["lesson_id"] for card in preview.json()["lessons"]] == [
        monday_late.id,
        tuesday_early.id,
    ]
    assert {monday_early.id, tuesday_late.id}.isdisjoint(
        card["lesson_id"] for card in preview.json()["lessons"]
    )


async def test_31_days_pass_32_are_refused_and_thirty_two_days_of_rule(
    async_client: AsyncClient, db_session
):
    seed = await _school(db_session, "limits")
    await add_version(db_session, seed, status="ACTIVE")
    await db_session.commit()
    headers = _headers("absence_limits")

    month_31 = _body(seed, date_from=date(2026, 9, 1), date_to=date(2026, 10, 1))
    accepted = await async_client.post(PREVIEW, json=month_31, headers=headers)
    assert accepted.status_code == 200, accepted.text
    month_32 = _body(seed, date_from=date(2026, 9, 1), date_to=date(2026, 10, 2))
    refused = await async_client.post(PREVIEW, json=month_32, headers=headers)
    assert refused.status_code == 422, refused.text

    version = await db_session.scalar(
        select(SchedulerVersionV1).where(
            SchedulerVersionV1.organization_id == seed.organization.id,
            SchedulerVersionV1.status == "ACTIVE",
        )
    )
    assert version is not None
    for index, day in enumerate((MONDAY, TUESDAY, WEDNESDAY, THURSDAY, FRIDAY)):
        await _lesson(db_session, seed, version, key=f"limit-{index}", day=day, hour=9)
    await db_session.commit()
    five_days = _body(seed, date_from=MONDAY, date_to=FRIDAY)
    response_five = await async_client.post(PREVIEW, json=five_days, headers=headers)
    assert response_five.status_code == 200, response_five.text
    assert response_five.json()["class_days"] == 5
    assert response_five.json()["suggest_dated_rule"] is False

    await _lesson(db_session, seed, version, key="limit-5", day=NEXT_MONDAY, hour=9)
    await db_session.commit()
    six_days = _body(seed, date_from=MONDAY, date_to=NEXT_MONDAY)
    response_six = await async_client.post(PREVIEW, json=six_days, headers=headers)
    assert response_six.status_code == 200, response_six.text
    assert response_six.json()["class_days"] == 6
    assert response_six.json()["suggest_dated_rule"] is True


def test_absence_period_request_validation_messages():
    base = {"teacher_id": 1, "date_from": "2026-09-08", "date_to": "2026-09-07"}
    with pytest.raises(ValidationError, match="O último dia não pode ser antes do primeiro."):
        schemas.AbsencePeriodRequest(**base)

    too_long = {"teacher_id": 1, "date_from": "2026-09-01", "date_to": "2026-10-02"}
    with pytest.raises(ValidationError, match="Uma falta tem no máximo 31 dias."):
        schemas.AbsencePeriodRequest(**too_long)

    same_day_hours = {
        "teacher_id": 1,
        "date_from": "2026-09-07",
        "date_to": "2026-09-07",
        "start_time": "11:00",
        "end_time": "11:00",
    }
    with pytest.raises(ValidationError, match="A hora de fim tem de ser depois da hora de início."):
        schemas.AbsencePeriodRequest(**same_day_hours)

    repeated = {
        "teacher_id": 1,
        "date_from": "2026-09-07",
        "date_to": "2026-09-07",
        "choices": [
            {"lesson_id": 4, "decision": "GAP"},
            {"lesson_id": 4, "decision": "GAP"},
        ],
    }
    with pytest.raises(ValidationError):
        schemas.AbsencePeriodRequest(**repeated)

    with pytest.raises(ValidationError):
        schemas.AbsenceChoice(lesson_id=4, decision="SUBSTITUTED")
    with pytest.raises(ValidationError):
        schemas.AbsenceChoice(lesson_id=4, decision="GAP", substitute_teacher_id=2)
    with pytest.raises(ValidationError):
        schemas.AbsenceChoice(
            lesson_id=4,
            decision="PENDING",
            substitute_teacher_id=2,
            substitute_subject_id=3,
        )
    with pytest.raises(ValidationError):
        schemas.AbsencePeriodRequest(
            teacher_id=1,
            date_from="2026-09-07",
            date_to="2026-09-07",
            unknown=1,
        )
    with pytest.raises(ValidationError):
        schemas.AbsencePeriodRecordRequest(
            teacher_id=1,
            date_from="2026-09-07",
            date_to="2026-09-07",
            fingerprint="a" * 63,
        )


async def test_unknown_foreign_teacher_and_teacher_role(
    async_client: AsyncClient, db_session, clerk_teacher_headers
):
    seed = await _school(db_session, "unknown")
    await add_version(db_session, seed, status="ACTIVE")
    other = await _school(db_session, "foreign")
    await db_session.commit()
    headers = _headers("absence_unknown")
    body = _body(seed, date_from=MONDAY, date_to=MONDAY)

    unknown = await async_client.post(
        PREVIEW, json={**body, "teacher_id": 999_999}, headers=headers
    )
    assert unknown.status_code == 404, unknown.text
    foreign = await async_client.post(
        PREVIEW, json={**body, "teacher_id": other.assignment.teacher_id}, headers=headers
    )
    assert foreign.status_code == 404, foreign.text

    teacher_role = await async_client.post(PREVIEW, json=body, headers=clerk_teacher_headers)
    assert teacher_role.status_code == 403, teacher_role.text

    with pytest.raises(AppError) as missing_teacher:
        await absence_period.preview_absence_period(
            db_session,
            seed.organization.id,
            schemas.AbsencePeriodRequest(**{**body, "teacher_id": other.assignment.teacher_id}),
            membership_id=seed.membership.id,
            now_utc=_at(MONDAY, 8),
        )
    assert (missing_teacher.value.kind, missing_teacher.value.detail) == (
        "not_found",
        "Professor não encontrado.",
    )


async def test_no_published_timetable_raises_the_lesson_context_error(
    async_client: AsyncClient, db_session
):
    seed = await _school(db_session, "unpublished")
    await db_session.commit()
    headers = _headers("absence_unpublished")
    body = _body(seed, date_from=MONDAY, date_to=MONDAY)
    response = await async_client.post(PREVIEW, json=body, headers=headers)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "scheduler_not_published"


async def test_empty_period_and_period_without_new_lessons(async_client: AsyncClient, db_session):
    seed = await _school(db_session, "empty")
    version = await add_version(db_session, seed, status="ACTIVE")
    await db_session.commit()
    org_id = seed.organization.id
    membership_id = seed.membership.id
    headers = _headers("absence_empty")
    body = _body(seed, date_from=MONDAY, date_to=MONDAY)
    empty_body = _body(seed, date_from=TUESDAY, date_to=TUESDAY)

    preview = await async_client.post(PREVIEW, json=body, headers=headers)
    assert preview.status_code == 200, preview.text
    assert preview.json()["lessons"] == []
    assert preview.json()["class_days"] == 0
    assert preview.json()["suggest_dated_rule"] is False
    record = await async_client.post(
        RECORD,
        json={**body, "fingerprint": preview.json()["fingerprint"]},
        headers=headers,
    )
    assert record.status_code == 422, record.text

    lesson = await _lesson(db_session, seed, version, key="kept-only", day=MONDAY, hour=9)
    await record_lesson_log(
        db_session,
        seed.organization.id,
        membership_id=seed.membership.id,
        lesson_id=lesson.id,
        status="OCCURRENCE",
        summary="Já registada.",
        notes=None,
        now_utc=_at(MONDAY, 9),
        planning_relevant=True,
    )
    await db_session.commit()
    kept_preview = await async_client.post(PREVIEW, json=body, headers=headers)
    assert kept_preview.status_code == 200, kept_preview.text
    assert {card["state"] for card in kept_preview.json()["lessons"]} == {"KEPT_ABSENCE"}
    kept_record = await async_client.post(
        RECORD,
        json={**body, "fingerprint": kept_preview.json()["fingerprint"]},
        headers=headers,
    )
    assert kept_record.status_code == 422, kept_record.text

    empty_preview = await async_client.post(PREVIEW, json=empty_body, headers=headers)
    with pytest.raises(AppError) as no_new:
        await absence_period.record_absence_period(
            db_session,
            org_id,
            schemas.AbsencePeriodRecordRequest(
                **body, fingerprint=kept_preview.json()["fingerprint"]
            ),
            membership_id=membership_id,
            now_utc=_at(MONDAY, 8),
        )
    assert no_new.value.detail == "Não há aulas novas para registar."
    with pytest.raises(AppError) as no_lessons:
        await absence_period.record_absence_period(
            db_session,
            org_id,
            schemas.AbsencePeriodRecordRequest(
                **empty_body, fingerprint=empty_preview.json()["fingerprint"]
            ),
            membership_id=membership_id,
            now_utc=_at(MONDAY, 8),
        )
    assert no_lessons.value.detail == "Não há aulas nesses dias."


async def test_card_states_come_from_the_existing_logs_before_recording(
    async_client: AsyncClient, db_session
):
    seed = await _school(db_session, "states")
    version = await add_version(db_session, seed, status="ACTIVE")
    cases = [
        ("none", None, {}, "NEW"),
        (
            "revoked",
            {"status": "REVOKED", "revoked_at": _at(MONDAY, 9)},
            {},
            "NEW",
        ),
        (
            "automatic",
            {"status": "COMPLETED", "counted_automatically": True},
            {},
            "NEW",
        ),
        ("occurrence", {"status": "OCCURRENCE"}, {}, "KEPT_ABSENCE"),
        (
            "gap",
            {"status": "OCCURRENCE", "decision": "GAP", "decided_at": _at(MONDAY, 9)},
            {},
            "KEPT_ABSENCE",
        ),
        (
            "withdrawn",
            {"status": "OCCURRENCE", "withdrawn_at": _at(MONDAY, 9)},
            {},
            "KEPT_ABSENCE",
        ),
        (
            "completed_person",
            {"status": "COMPLETED"},
            {},
            "KEPT_GIVEN",
        ),
        (
            "withdrawn_then_reverted",
            {"status": "REVOKED", "revoked_at": _at(MONDAY, 9), "withdrawn_at": _at(MONDAY, 9)},
            {},
            "KEPT_ABSENCE",
        ),
        ("submitted", {"status": "SUBMITTED"}, {}, "KEPT_GIVEN"),
        ("rejected", {"status": "REJECTED"}, {}, "NEW"),
        (
            "gap_reverted_submitted_then_rejected",
            {"status": "REJECTED", "decision": "GAP", "decided_at": _at(MONDAY, 9)},
            {},
            "KEPT_ABSENCE",
        ),
        (
            "gap_reverted_then_given",
            {"status": "COMPLETED", "decision": "GAP", "decided_at": _at(MONDAY, 9)},
            {},
            "KEPT_GIVEN",
        ),
        (
            "given",
            {"status": "COMPLETED", "decision": "GIVEN", "decided_at": _at(MONDAY, 9)},
            {},
            "KEPT_GIVEN",
        ),
    ]
    expected = {}
    for index, (name, log_fields, _extra, state) in enumerate(cases):
        lesson = await _lesson(
            db_session,
            seed,
            version,
            key=f"state-{name}",
            day=MONDAY + timedelta(days=index),
            hour=9,
        )
        expected[lesson.id] = state
        if log_fields:
            fields = {
                "organization_id": seed.organization.id,
                "school_year_id": seed.year.id,
                "lesson_id": lesson.id,
                "status": log_fields["status"],
                "decision": log_fields.get("decision"),
                "decided_at": log_fields.get("decided_at"),
                "decided_by_membership_id": seed.membership.id
                if log_fields.get("decision")
                else None,
                "withdrawn_at": log_fields.get("withdrawn_at"),
                "revoked_at": log_fields.get("revoked_at"),
                "revoked_reason": "Motivo" if log_fields["status"] == "REVOKED" else None,
                "summary": "Registo.",
                "revision": 1,
                "logged_by_membership_id": seed.membership.id,
                "logged_at": lesson.ends_at,
                "counted_automatically": log_fields.get("counted_automatically", False),
                "created_at": lesson.ends_at,
                "updated_at": lesson.ends_at,
            }
            db_session.add(SchedulerLessonLogV1(**fields))
    await db_session.commit()
    headers = _headers("absence_states")
    body = _body(
        seed,
        date_from=MONDAY,
        date_to=MONDAY + timedelta(days=len(cases) - 1),
        without_choice="GAP",
    )
    preview = await async_client.post(PREVIEW, json=body, headers=headers)
    assert preview.status_code == 200, preview.text
    got = {card["lesson_id"]: card["state"] for card in preview.json()["lessons"]}
    assert got == expected
    for card in preview.json()["lessons"]:
        if card["state"] != "NEW":
            assert (card["decision"], card["candidates"], card["choice_refused"]) == (
                None,
                [],
                False,
            )


def test_joint_card_state_keeps_the_whole_card():
    assert absence_period.card_state(["NEW", "NEW"]) == "NEW"
    assert absence_period.card_state(["NEW", "KEPT_GIVEN"]) == "KEPT_GIVEN"
    assert absence_period.card_state(["KEPT_GIVEN", "KEPT_ABSENCE"]) == "KEPT_ABSENCE"
    assert absence_period.card_state(["NEW", "KEPT_ABSENCE"]) == "KEPT_ABSENCE"


def test_a_refused_choice_falls_back_to_the_first_candidate():
    candidates = [
        {"teacher_id": 5, "subject_id": 7},
        {"teacher_id": 6, "subject_id": 8},
    ]
    refused = absence_period.decide_card(
        schemas.AbsenceChoice(
            lesson_id=1,
            decision="SUBSTITUTED",
            substitute_teacher_id=9,
            substitute_subject_id=9,
        ),
        candidates,
        "SUGGESTED",
    )
    assert (
        refused.decision,
        refused.substitute_teacher_id,
        refused.substitute_subject_id,
        refused.choice_refused,
    ) == ("SUBSTITUTED", 5, 7, True)
    accepted = absence_period.decide_card(
        schemas.AbsenceChoice(
            lesson_id=1,
            decision="SUBSTITUTED",
            substitute_teacher_id=6,
            substitute_subject_id=8,
        ),
        candidates,
        "GAP",
    )
    assert (
        accepted.decision,
        accepted.substitute_teacher_id,
        accepted.substitute_subject_id,
        accepted.choice_refused,
    ) == ("SUBSTITUTED", 6, 8, False)
    no_candidate = absence_period.decide_card(None, [], "SUGGESTED")
    assert (no_candidate.decision, no_candidate.choice_refused) == ("GAP", False)
    forced_gap = absence_period.decide_card(None, candidates, "GAP")
    assert (forced_gap.decision, forced_gap.substitute_teacher_id) == ("GAP", None)
    pending = absence_period.decide_card(
        schemas.AbsenceChoice(lesson_id=1, decision="PENDING"), candidates, "SUGGESTED"
    )
    assert pending.decision == "PENDING"


async def test_preview_locks_the_school_year_state_before_reading_lessons(db_session):
    seed = await _school(db_session, "lock")
    version = await add_version(db_session, seed, status="ACTIVE")
    await _lesson(db_session, seed, version, key="lock-1", day=MONDAY, hour=9)
    await db_session.commit()
    statements: list[str] = []

    def _capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement)

    sync_bind = db_session.sync_session.bind
    event.listen(sync_bind, "before_cursor_execute", _capture)
    try:
        await absence_period.preview_absence_period(
            db_session,
            seed.organization.id,
            schemas.AbsencePeriodRequest(
                **_body(seed, date_from=MONDAY, date_to=MONDAY, without_choice="GAP")
            ),
            membership_id=seed.membership.id,
            now_utc=_at(MONDAY, 8),
        )
    finally:
        event.remove(sync_bind, "before_cursor_execute", _capture)

    lock_index = next(
        index
        for index, sql in enumerate(statements)
        if "scheduler_school_year_state" in sql and "FOR UPDATE" in sql
    )
    lesson_index = next(
        index for index, sql in enumerate(statements) if "FROM scheduler_lesson_v1" in sql
    )
    assert lock_index < lesson_index


async def test_contract_error_messages_and_fingerprint_conflict_detail(
    async_client: AsyncClient, db_session
):
    seed = await _school(db_session, "messages")
    version = await add_version(db_session, seed, status="ACTIVE")
    lesson = await _lesson(db_session, seed, version, key="messages-1", day=MONDAY, hour=9)
    await db_session.commit()
    org_id = seed.organization.id
    membership_id = seed.membership.id
    lesson_id = lesson.id
    body = _body(
        seed,
        date_from=MONDAY,
        date_to=MONDAY,
        choices=[{"lesson_id": lesson_id, "decision": "GAP"}],
    )
    preview = await absence_period.preview_absence_period(
        db_session,
        org_id,
        schemas.AbsencePeriodRequest(**body),
        membership_id=membership_id,
        now_utc=_at(MONDAY, 8),
    )
    await db_session.commit()
    stale = schemas.AbsencePeriodRecordRequest(**body, fingerprint="0" * 64)
    with pytest.raises(AppError) as conflict:
        await absence_period.record_absence_period(
            db_session,
            org_id,
            stale,
            membership_id=membership_id,
            now_utc=_at(MONDAY, 8),
        )
    assert (conflict.value.kind, conflict.value.code, conflict.value.detail) == (
        "conflict",
        "absence_period_changed",
        "A lista de aulas mudou. Veja a lista atualizada.",
    )
    assert preview["fingerprint"] != stale.fingerprint

    stale_choice = {
        "teacher_id": body["teacher_id"],
        "date_from": MONDAY.isoformat(),
        "date_to": MONDAY.isoformat(),
        "choices": [{"lesson_id": lesson_id, "decision": "GAP"}],
    }
    # The lesson is still NEW because the refused record rolled back.
    await record_lesson_log(
        db_session,
        org_id,
        membership_id=membership_id,
        lesson_id=lesson_id,
        status="OCCURRENCE",
        summary="Falta.",
        notes=None,
        now_utc=_at(MONDAY, 9),
        planning_relevant=True,
    )
    await db_session.commit()
    with pytest.raises(AppError) as changed_list:
        await absence_period.preview_absence_period(
            db_session,
            org_id,
            schemas.AbsencePeriodRequest(**stale_choice),
            membership_id=membership_id,
            now_utc=_at(MONDAY, 8),
        )
    assert (changed_list.value.code, changed_list.value.detail) == (
        "absence_period_changed",
        "A lista de aulas mudou. Veja a lista atualizada.",
    )


async def test_more_lessons_do_not_read_the_configuration_again(db_session):
    """An absence of a week took 15 s with the real school year: every lesson read it all again."""
    seed = await _school(db_session, "steady")
    version = await add_version(db_session, seed, status="ACTIVE")
    for day in (MONDAY, TUESDAY, WEDNESDAY, THURSDAY):
        await _timeslot(db_session, seed, day, 9)
        await _lesson(db_session, seed, version, key=f"steady-{day}", day=day, hour=9)
    await db_session.commit()
    organization_id, membership_id = seed.organization.id, seed.membership.id
    body = _body(seed, date_from=MONDAY, date_to=MONDAY, without_choice="GAP")
    sync_bind = db_session.sync_session.bind

    async def _reads(date_to: date) -> dict[str, int]:
        statements: list[str] = []

        def _capture(_conn, _cursor, statement, _parameters, _context, _executemany):
            statements.append(statement)

        event.listen(sync_bind, "before_cursor_execute", _capture)
        try:
            preview = await absence_period.preview_absence_period(
                db_session,
                organization_id,
                schemas.AbsencePeriodRequest(**body | {"date_to": date_to}),
                membership_id=membership_id,
                now_utc=_at(MONDAY, 8),
            )
        finally:
            event.remove(sync_bind, "before_cursor_execute", _capture)
        assert preview["gaps"] == (date_to - MONDAY).days + 1
        return {
            table: sum(f"FROM {table} " in " ".join(sql.split()) for sql in statements)
            for table in (
                "scheduler_school_year",
                "scheduler_version_v1",
                "school_calendar_event",
                "school_meeting",
                "class_subject_link",
                "organization_settings",
            )
        }

    two, four = await _reads(TUESDAY), await _reads(THURSDAY)

    assert min(two.values()) > 0
    assert four == two
